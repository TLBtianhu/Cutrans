// Standalone compiler component. The host caches the linked native image after
// ct30_dylib finishes linking the relocatable object in this process.
#include "Backend.h"
#include "Target.h"
#include "Portable.h"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>
#include <llvm/ADT/StringSet.h>
#include <llvm/Bitcode/BitcodeReader.h>
#include <llvm/Config/llvm-config.h>
#include <llvm/ExecutionEngine/Orc/CompileUtils.h>
#include <llvm/ExecutionEngine/Orc/JITTargetMachineBuilder.h>
#include <llvm/IR/DiagnosticInfo.h>
#include <llvm/IR/DiagnosticPrinter.h>
#include <llvm/IR/Verifier.h>
#include <llvm/Linker/Linker.h>
#include <llvm/Passes/PassBuilder.h>
#include <llvm/Support/MemoryBuffer.h>
#include <llvm/Support/TargetSelect.h>
#include <llvm/Support/raw_ostream.h>
#include <llvm/Transforms/IPO/GlobalDCE.h>
#include <llvm/Transforms/IPO/Internalize.h>
using namespace llvm;
using namespace llvm::orc;

namespace {
struct Failure {
    char *data;
    size_t size;
    Failure(char *p, size_t n) : data(p), size(n) { if (data && size) *data = 0; }
    int set(const Twine &text) {
        if (data && size && !*data) std::snprintf(data, size, "%s", text.str().c_str());
        return 0;
    }
};

bool entryABI(const Function &f, unsigned n) {
    auto valid = [](Type *t) { return t->isPointerTy() && t->getPointerAddressSpace() == 0; };
    if (!valid(f.getReturnType()) || f.arg_size() != n || f.isVarArg() ||
        f.getCallingConv() != CallingConv::C || !f.hasExternalLinkage() || !f.hasDefaultVisibility())
        return false;
    for (const auto &a : f.args())
        if (!valid(a.getType()) || a.hasByValAttr() || a.hasStructRetAttr() ||
            a.hasInAllocaAttr() || a.hasByRefAttr())
            return false;
    return true;
}

// LLVM's default diagnostic handler may exit on a link error. Every public call
// uses a private context and propagates all IR errors through the C interface.
struct Job {
    Failure failure;
    bool failed = false;
    LLVMContext context;
    Job(char *p, size_t n) : failure(p, n) {
        context.setDiagnosticHandlerCallBack([](const DiagnosticInfo *d, void *arg) {
            if (d->getSeverity() != DS_Error) return;
            std::string msg;
            raw_string_ostream out(msg);
            DiagnosticPrinterRawOStream printer(out);
            d->print(printer);
            static_cast<Job *>(arg)->reject("LLVM: " + msg);
        }, this);
    }
    int reject(const Twine &msg) { failed = true; return failure.set(msg); }
    bool verify(Module &m) {
        std::string msg;
        raw_string_ostream out(msg);
        if (verifyModule(m, &out)) return reject("LLVM verification: " + msg);
        return !failed;
    }

    std::unique_ptr<Module> read(CTIR input, const Module *consumer = nullptr, bool imports = false,
                                 bool *wasPortable = nullptr) {
        if (!input.data || input.size < 16) {
            reject("Missing or truncated LLVM bitcode");
            return {};
        }
        auto buffer = MemoryBufferRef(StringRef(static_cast<const char *>(input.data), input.size), "Cutrans");
        auto result = parseBitcodeFile(buffer, context);
        if (!result) {
            reject("Bitcode: " + toString(result.takeError()));
            return {};
        }
        Module &m = **result;
        if (!verify(m)) return {};
        const auto &host = cutrans::native();
        if (!host.builder) {
            reject("No LLVM native target");
            return {};
        }
        bool portable = m.getModuleFlag(cutrans::portable::marker) != nullptr;
        if (wasPortable) *wasPortable = portable;
        if (portable && imports) {
            reject("portable64: independent library cannot import other modules");
            return {};
        }
        auto invalid = portable ? cutrans::portable::validate(m) : host.validate(m);
        if (!invalid.empty()) {
            reject((portable ? "portable64: " : "") + invalid);
            return {};
        }
        for (Function &f : m) {
            auto name = f.getName();
            const unsigned n = name == "ct_interact" ? 5 :
                               name == "ct_action" ? 4 :
                               name == "ct_draw" ? 3 :
                               (name == "ct_render" || name == "ct_validate" ||
                                name == "ct_locate" || name == "ct_play" ||
                                name == "ct_service") ? 2 : 0;
            if (!n || f.isDeclaration()) continue;
            if (portable) {
                reject("portable64: reserved entry " + name);
                return {};
            }
            if (!entryABI(f, n)) {
                reject("ABI 49 signature mismatch: " + name + ", expected C pointer return and " +
                       Twine(n) + " pointer parameters");
                return {};
            }
        }
        if (portable) {
            m.eraseNamedMetadata(m.getModuleFlagsMetadata());
            m.setTargetTriple(consumer ? consumer->getTargetTriple() : host.builder->getTargetTriple());
            m.setDataLayout(*host.layout);
            // A portable function has no ISA requirements. Match the consumer
            // when linked so the inliner needn't assume a stronger host ISA.
            if (consumer) for (const auto &caller : *consumer) {
                if (caller.isDeclaration()) continue;
                for (auto key : {"target-cpu", "target-features", "tune-cpu"}) {
                    if (!caller.hasFnAttribute(key)) continue;
                    for (auto &f : m) if (!f.isDeclaration()) f.addFnAttr(caller.getFnAttribute(key));
                }
                break;
            }
            if (!verify(m)) return {};
        }
        return std::move(*result);
    }
};

bool visible(const Function &f) {
    return !f.isDeclarationForLinker() && f.hasExternalLinkage() && f.hasDefaultVisibility() &&
           f.getCallingConv() == CallingConv::C && f.hasName() &&
           f.getName().find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") == StringRef::npos;
}

template <class Caller>
bool sameABI(const Caller &a, const Function &b) {
    if (a.getFunctionType() != b.getFunctionType() || a.getCallingConv() != b.getCallingConv()) return false;
    auto x = a.getAttributes(), y = b.getAttributes();
    for (auto kind : {Attribute::SExt, Attribute::ZExt, Attribute::InReg})
        if (x.getRetAttr(kind) != y.getRetAttr(kind)) return false;
    for (unsigned i = 0; i < a.arg_size(); ++i)
        for (auto kind : {Attribute::SExt, Attribute::ZExt, Attribute::InReg, Attribute::StructRet,
                          Attribute::ByVal, Attribute::ByRef, Attribute::InAlloca, Attribute::Preallocated,
                          Attribute::SwiftSelf, Attribute::SwiftError, Attribute::SwiftAsync, Attribute::Nest})
            if (x.getParamAttr(i, kind) != y.getParamAttr(i, kind)) return false;
    return true;
}

bool linkLibraries(Job &job, Module &root, ArrayRef<CTIR> imports, StringSet<> &providers) {
    std::vector<std::unique_ptr<Module>> libraries;
    StringMap<const Function *> signatures;
    for (const CTIR &input : imports) {
        auto lib = job.read(input, &root);
        if (!lib) return false;
        if (lib->getDataLayout() != root.getDataLayout()) return job.reject("Library layout mismatch");
        for (auto &g : lib->globals())
            if (!g.hasInitializer() || !g.isConstant() || g.isThreadLocal())
                return job.reject("Expected pure function library, found global " + g.getName());
        if (!lib->alias_empty() || !lib->ifunc_empty() || !lib->getModuleInlineAsm().empty())
            return job.reject("Unsupported library alias, indirect function or module assembly");
        for (Function &def : *lib) {
            if (def.hasLocalLinkage() || def.isDeclaration()) continue;
            StringRef name = def.getName();
            if (!visible(def) || def.isVarArg()) return job.reject("Expected C function: " + name);
            if (!providers.insert(name).second) return job.reject("Duplicate library function: " + name);
            signatures[name] = &def;
        }
        libraries.push_back(std::move(lib));
    }
    // Check *every* consumer before the linker coalesces declarations. With
    // opaque pointers, two arms of a diamond could disagree on the ancestor's
    // parameter types without triggering a verifier error after the merge.
    auto check = [&](const Module &module) -> bool {
        for (const auto &v : module.global_values()) {
            if (v.hasLocalLinkage()) continue;
            auto it = signatures.find(v.getName());
            if (it == signatures.end() || it->second == &v) continue;
            auto *decl = dyn_cast<Function>(&v);
            if (!decl || !decl->isDeclaration())
                return job.reject("Conflicting function: " + v.getName());
            if (!sameABI(*decl, *it->second))
                return job.reject("Library signature mismatch: " + v.getName());
            for (auto *user : decl->users()) {
                auto *call = dyn_cast<CallBase>(user);
                if (call && call->getCalledOperand() == decl && !sameABI(*call, *it->second))
                    return job.reject("Library call signature mismatch: " + v.getName());
            }
        }
        return true;
    };
    if (!check(root)) return false;
    for (const auto &lib : libraries) if (!check(*lib)) return false;
    signatures.clear();
    Linker linker(root);
    // The caller supplies dependencies first. Consume libraries in reverse so
    // references from both arms of a diamond exist before their ancestor.
    for (auto &lib : reverse(libraries)) {
        if (linker.linkInModule(std::move(lib), Linker::LinkOnlyNeeded) || job.failed)
            return job.reject("LLVM library link failed");
    }
    return job.verify(root);
}

void optimize(Module &m, TargetMachine &tm, const StringSet<> &providers) {
    LoopAnalysisManager loops;
    FunctionAnalysisManager functions;
    CGSCCAnalysisManager scc;
    ModuleAnalysisManager modules;
    PassBuilder pb(&tm);
    pb.registerModuleAnalyses(modules);
    pb.registerCGSCCAnalyses(scc);
    pb.registerFunctionAnalyses(functions);
    pb.registerLoopAnalyses(loops);
    pb.crossRegisterProxies(loops, functions, scc, modules);
    ModulePassManager passes;
    if (!providers.empty()) {
        passes.addPass(InternalizePass([&](const GlobalValue &v) { return !providers.contains(v.getName()); }));
        passes.addPass(GlobalDCEPass());
    }
    passes.addPass(pb.buildPerModuleDefaultPipeline(OptimizationLevel::O2));
    passes.run(m, modules);
}

} // namespace

const char *ct30_version() {
    return cutrans::native().identity.c_str();
}

int ct30_inspect(CTIR input, char *names, size_t cap, char *error, size_t n) {
    Job job(error, n);
    if (!names || !cap) return job.reject("Missing output buffer");
    names[0] = 0;
    bool portable = false;
    auto m = job.read(input, nullptr, false, &portable);
    if (!m) return 0;
    std::vector<const Function *> list;
    for (auto &f : *m) if (visible(f)) list.push_back(&f);
    std::sort(list.begin(), list.end(), [](auto a, auto b) { return a->getName() < b->getName(); });
    std::string result;
    for (const auto *f : list) {
        // The format may be installed later. Record the ABI without guessing
        // which of the package's ordinary library exports will be selected.
        if (!portable && entryABI(*f, 3)) result.push_back('@');
        result.append(f->getName().str());
        result.push_back('\n');
    }
    if (result.size() >= cap) return job.reject("Symbol buffer too small");
    std::memcpy(names, result.c_str(), result.size() + 1);
    return 1;
}

int ct30_compile(CTIR input, const CTIR *imports, size_t count, const char *path, char *error, size_t n) {
    Job job(error, n);
    if (!path || !*path || (count && !imports)) return job.reject("Bad compile arguments");
    auto m = job.read(input, nullptr, count != 0);
    if (!m) return 0;
    StringSet<> providers;
    if (count && !linkLibraries(job, *m, {imports, count}, providers)) return 0;
    auto target = *cutrans::native().builder;
    target.getTargetTriple() = m->getTargetTriple();
    auto tm = target.createTargetMachine();
    if (!tm) return job.reject(toString(tm.takeError()));
    if (m->getDataLayout() != (*tm)->createDataLayout()) return job.reject("Target layout mismatch");
    for (auto &f : *m) {
        // AArch64 LLVM implements Darwin stack probes inline.
        if (m->getTargetTriple().isMacOSX() &&
            (f.hasFnAttribute("probe-stack") || m->getModuleFlag("probe-stack")))
            f.addFnAttr("probe-stack", "inline-asm");
    }
    optimize(*m, **tm, providers);
    if (m->getTargetTriple().isOSWindows()) {
        for (auto &f : *m) if (visible(f)) f.setDLLStorageClass(GlobalValue::DLLExportStorageClass);
        // MSVC x64 objects with floating-point arithmetic refer to a CRT
        // marker even when the whole function fits in one machine instruction.
        if (!m->getNamedValue("_fltused")) {
            auto *i32 = Type::getInt32Ty(m->getContext());
            new GlobalVariable(*m, i32, false, GlobalValue::ExternalLinkage,
                               ConstantInt::get(i32, 0), "_fltused");
        }
    }
    if (!job.verify(*m)) return 0;
    SimpleCompiler compiler(**tm);
    auto object = compiler(*m);
    if (!object) return job.reject(toString(object.takeError()));
    if (job.failed) return 0;
    std::error_code ec;
    raw_fd_ostream out(path, ec);
    if (ec) return job.reject(ec.message());
    out << (*object)->getBuffer();
    out.close();
    if (out.has_error()) {
        auto why = out.error().message();
        out.clear_error();
        return job.reject(why);
    }
    return 1;
}
