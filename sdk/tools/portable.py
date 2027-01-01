"""ABI 49 portable64. Normalize only Zig 0.17.1's freestanding scalar IR.

The compiler driver requires a recognized architecture even for bitcode.
Use one fixed LP64 little-endian carrier with no OS, libc, SDK or vector ISA.
The consumer checks the same layout, marker and IR before target lowering.
"""
import re


FRONTEND = "riscv64-freestanding"
TRIPLE = "riscv64-unknown-none"
LAYOUT = "e-m:e-p:64:64-i64:64-i128:128-n32:64-S128"
FLAG = '!{i32 1, !"cutrans.portable64", i32 49}'
SCALARS = {"i32": "i32", "u32": "i32", "i64": "i64", "u64": "i64",
           "f32": "float", "f64": "double"}
INTRINSIC = re.compile(
    r"llvm\.(?:(?:fabs|sqrt|sin|cos|floor|ceil|trunc|round|fma|fmuladd|minnum|maxnum|minimum|maximum)\.f(?:32|64)"
    r"|(?:abs|smin|smax|umin|umax|ctlz|cttz|ctpop|bswap|bitreverse|fshl|fshr)\.i(?:8|16|32|64)"
    r"|assume|lifetime\.(?:start|end)\.p0|mem(?:cpy|move)\.p0\.p0\.i64|memset\.p0\.i64)"
)
INSTRUCTIONS = frozenset("""
    ret br switch unreachable fneg add fadd sub fsub mul fmul udiv sdiv fdiv urem srem frem
    shl lshr ashr and or xor alloca load store getelementptr trunc zext sext fptrunc fpext
    fptoui fptosi uitofp sitofp bitcast icmp fcmp phi select call freeze
""".split())
GROUP_ATTRIBUTES = frozenset("""
    alwaysinline cold hot inlinehint mustprogress nocallback nocreateundeforpoison nofree noinline
    norecurse noredzone noreturn nosync nounwind speculatable willreturn uwtable
""".split())


def scalar(kind, result=False):
    if kind in SCALARS:
        return SCALARS[kind]
    if result and kind == "void":
        return "void"
    if re.fullmatch(r"\??(?:\[\*\]|\*)\s*(?:const\s+)?(?:[iu](?:8|16|32|64)|f(?:32|64))", kind):
        return "ptr"
    raise ValueError(f"portable64 导出不支持 {kind}，请写明 i32/u32/i64/u64/f32/f64 或标量缓冲区指针")


def checked_source(root, modules):
    """Check the author's imports before folded target constants disappear."""
    pending, seen = [root], set()
    while pending:
        path = pending.pop().resolve()
        if path in seen:
            continue
        seen.add(path)
        # Preserve ordinary string tokens for @import, skip comments, character
        # literals and multiline strings. Don't mistake source examples for code.
        text = re.sub(r'//[^\n]*|\\\\[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                      lambda m: m[0] if m[0].startswith('"') else " ", path.read_text(encoding="utf-8"))
        for match in re.finditer(r'@import\s*\(\s*"([^"\\]*)"\s*,?\s*\)|"(?:\\.|[^"\\])*"', text):
            name = match[1]
            if name is None:
                continue
            if name == "builtin":
                raise ValueError(f"portable64 · {path.name} 不能依赖编译目标 builtin")
            if name in modules:
                pending.append(root.parent / modules[name])
            elif name.endswith(".zig"):
                pending.append(path.parent / name)
        clean = re.sub(r'"(?:\\.|[^"\\])*"', " ", text)
        target = re.search(r'\b(?:c_long|c_ulong|c_longdouble)\b|@cImport\b', clean)
        if target:
            raise ValueError(f"portable64 · {path.name} 不能使用平台相关的 {target[0]}")
        if path == root.resolve():
            source = clean
    return source


def signatures(source, reserved):
    # Small aggregates and c_long can already look like a valid i64 in IR.
    # Check explicitly spelled Zig exports too, before accepting any ABI.
    exports = {}
    for match in re.finditer(r"\bexport\s+fn\s+([a-zA-Z_]\w*)\s*\(([^()]*)\)\s*"
                             r"(?:callconv\(\.c\)\s*)?([^{}]+)\{", source):
        name, args, result = match.groups()
        if name in reserved or name in exports:
            raise ValueError(f"portable64 导出 {name} 重复或为宿主保留入口")
        params = []
        for arg in args.strip().rstrip(",").split(",") if args.strip() else ():
            params.append(scalar(arg.partition(":")[2].strip()))
        exports[name] = (scalar(result.strip(), result=True), params)
    if not exports:
        raise ValueError("portable64 请在 plugin.zig 直接用 export fn 导出标量函数")
    return exports


def check_group(line):
    # Only remove the compiler's known target settings and optimization hints.
    # In particular, silently removing 'naked' can change a function's ABI.
    attrs = re.fullmatch(r"attributes #\d+ = \{ (.+) \}", line)
    if attrs:
        rest = re.sub(r'memory\([^()]*\)|"frame-pointer"="all"|"target-features"="\+64bit,[^"]+"',
                      " ", attrs[1])
        if not set(rest.split()) - GROUP_ATTRIBUTES:
            return
    raise ValueError(f"portable64 不支持此 LLVM 函数属性 · {line[:150]}")


def check_instruction(code):
    if (code in ("}", "]") or re.fullmatch(r"[\w.$-]+:", code)
            or re.match(r"i\d+ (?:-?\d+|false|true), label %", code)):
        return
    op = re.match(r"(?:%[\w.$-]+ = )?(?:(?:tail|notail) )?(\w+)\b", code)
    if not op or op[1] not in INSTRUCTIONS:
        raise ValueError(f"portable64 不支持此 LLVM 指令 · {code[:140]}")


def normalize(ir, signatures_by_name):
    expected = (f'target datalayout = "{LAYOUT}"', 'target triple = "riscv64-unknown-unknown-unknown"')
    if tuple(re.findall(r"^target .+$", ir, re.MULTILINE)) != expected:
        raise ValueError("portable64 需要固定的 64 位小端 freestanding 编译环境")
    flags = re.findall(r"^!llvm.module.flags = !\{!(\d+)\}$", ir, re.MULTILINE)
    if len(flags) != 1 or f'!{flags[0]} = !{{i32 1, !"target-abi", !"lp64d"}}' not in ir.splitlines():
        raise ValueError("portable64 编译器的模块标志与预期不符")
    public, functions, calls = {}, set(), set()
    lines = []
    for raw in ir.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("!"):
            # Discard the checked carrier ABI and optimization metadata.
            if line.startswith("!llvm.module.flags") or re.match(r"!\d+ = ", line):
                continue
            raise ValueError(f"portable64 不支持模块元数据 {line[:120]}")
        if line.startswith("attributes #"):
            # Discard the entire group, including frame-pointer, target-features,
            # noredzone and uwtable. LLVM reconstitutes intrinsic properties.
            check_group(line)
            continue
        if line == expected[1]:
            line = f'target triple = "{TRIPLE}"'
        if line.startswith(("target ", "source_filename = ")):
            lines.append(line)
            continue
        # i32 on the carrier is sign-extended to XLEN. The receiving target
        # chooses how to pass i32, for both definitions and direct call sites.
        if not line.startswith("@"):
            line = re.sub(r"(?<!\S)(?:signext|zeroext|returned)(?: |(?=[,)]))", "", line)
            line = re.sub(r" #\d+(?=\s|$|,)", "", line)
            line = re.sub(r", !(?:llvm\.loop|alias\.scope|noalias|prof|range|tbaa|nonnull|noundef) !\d+", "", line)
        code = re.sub(r'c"[^"]*"', "", line).split(";", 1)[0].strip()
        if re.search(r"(?<![%@.\w])(?:asm|volatile|atomic|syncscope|thread_local|externally_initialized|"
                     r"addrspace|byval|byref|inalloca|inreg|sret|nest|returned|elementtype|preallocated|"
                     r"swiftself|swifterror|swiftasync|dllimport|dllexport|section|comdat|blockaddress|"
                     r"ptrtoint|inttoptr|va_arg|indirectbr|callbr|invoke|landingpad|resume|catchswitch|"
                     r"target|half|bfloat|x86_fp80|ppc_fp128|fp128|i(?!(?:1|8|16|32|64)\b)\d+)\b"
                     r"|\.\.\.|[<>!]|(?<![.%@\w])(?!(?:fastcc)\b)(?:\w*cc|cc \d+)\b", code):
            raise ValueError(f"portable64 不支持此 LLVM 语句 · {line[:160]}")
        if "{" in code.removesuffix(" {") or ("}" in code and code != "}"):
            raise ValueError(f"portable64 不接受 LLVM 聚合值 · {line[:120]}")
        if line.startswith("@") and not re.match(
                r"@\S+ = private (?:unnamed_addr )?constant (?:\[\d+ x )?(?:i\d+|float|double)\b", line):
            raise ValueError(f"portable64 仅接受私有只读常量 · {line[:120]}")
        if line.startswith("declare "):
            fn = re.search(r"@([\w.$-]+)\(", line)
            if not fn or not INTRINSIC.fullmatch(fn[1]):
                raise ValueError(f"portable64 不支持外部函数 · {line[:120]}")
            functions.add(fn[1])
        if line.startswith("define "):
            fn = re.fullmatch(r"define (.*?)@([\w.$-]+)\((.*)\)(?: (?:local_)?unnamed_addr)? \{", line)
            if not fn:
                raise ValueError(f"portable64 不能识别函数签名 · {line[:150]}")
            head, name, params = fn.groups()
            functions.add(name)
            if not head.startswith(("internal ", "private ")):
                if "fastcc" in head:
                    raise ValueError(f"portable64 对外函数 {name} 必须使用 C 调用约定")
                values = re.sub(r"\([^()]*\)", "", params)
                public[name] = (head.split()[-1], [arg.strip().split()[0] for arg in values.split(",") if arg])
        if not line.startswith(("define ", "declare ", "@")):
            check_instruction(code)
        if re.search(r"(?<![%@.\w])call\s", code):
            fn = re.search(r"@([\w.$-]+)\(", line)
            if not fn:
                raise ValueError(f"portable64 不能间接调用函数 · {line[:120]}")
            calls.add(fn[1])
        lines.append(line)
    if calls - functions:
        raise ValueError("portable64 缺少函数定义 " + ", ".join(sorted(calls - functions)))
    if public != signatures_by_name:
        raise ValueError(f"portable64 导出签名和源码不符，实际 {public}，源码 {signatures_by_name}")
    lines.extend(["!llvm.module.flags = !{!0}", "!0 = " + FLAG])
    return "\n".join(lines) + "\n"
