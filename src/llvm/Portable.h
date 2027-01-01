#pragma once
#include <llvm/ADT/StringExtras.h>
#include <llvm/IR/InstIterator.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/Intrinsics.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/Operator.h>

namespace cutrans::portable {
using namespace llvm;

constexpr StringLiteral marker = "cutrans.portable64";
constexpr StringLiteral triple = "riscv64-unknown-none";
constexpr StringLiteral layout = "e-m:e-p:64:64-i64:64-i128:128-n32:64-S128";

// The carrier is not a supported execution target. Never re-target ordinary
// bitcode. Check the flag, the exact layout and the entire IR subset first.
inline bool envelope(const Module &m) {
    SmallVector<Module::ModuleFlagEntry> flags;
    m.getModuleFlagsMetadata(flags);
    if (m.getTargetTriple().str() != triple || m.getDataLayoutStr() != layout ||
        m.named_metadata_size() != 1 || flags.size() != 1 ||
        flags[0].Behavior != Module::Error || flags[0].Key->getString() != marker) return false;
    const auto *abi = mdconst::dyn_extract<ConstantInt>(flags[0].Val);
    return abi && abi->getBitWidth() == 32 && abi->equalsInt(46);
}

inline bool scalar(Type *t, bool local) {
    return t->isFloatTy() || t->isDoubleTy() || t->isIntegerTy(32) || t->isIntegerTy(64) ||
           (t->isPointerTy() && t->getPointerAddressSpace() == 0) ||
           (local && (t->isIntegerTy(1) || t->isIntegerTy(8) || t->isIntegerTy(16)));
}

inline bool storage(Type *t) {
    while (auto *a = dyn_cast<ArrayType>(t)) t = a->getElementType();
    return scalar(t, true);
}

inline bool intrinsic(const Function &f) {
    // The generic verifier can leave an unused declaration unchecked.
    // Validate its prototype before looking at any intrinsic argument.
    const auto id = f.getIntrinsicID();
    SmallVector<Type *> types;
    if (!id || Intrinsic::isTargetIntrinsic(id) ||
        !Intrinsic::getIntrinsicSignature(id, f.getFunctionType(), types) ||
        Intrinsic::getNameNoUnnamedTypes(id, types) != f.getName()) return false;
    switch (id) {
    case Intrinsic::fabs: case Intrinsic::sqrt: case Intrinsic::sin: case Intrinsic::cos:
    case Intrinsic::floor: case Intrinsic::ceil: case Intrinsic::trunc: case Intrinsic::round:
    case Intrinsic::fma: case Intrinsic::fmuladd: case Intrinsic::minnum: case Intrinsic::maxnum:
    case Intrinsic::minimum: case Intrinsic::maximum: case Intrinsic::assume:
    case Intrinsic::lifetime_start: case Intrinsic::lifetime_end:
        return true;
    case Intrinsic::abs: case Intrinsic::smin: case Intrinsic::smax: case Intrinsic::umin: case Intrinsic::umax:
    case Intrinsic::ctlz: case Intrinsic::cttz: case Intrinsic::ctpop: case Intrinsic::bswap:
    case Intrinsic::bitreverse: case Intrinsic::fshl: case Intrinsic::fshr:
        return !f.getReturnType()->isIntegerTy(1);
    case Intrinsic::memcpy: case Intrinsic::memmove: case Intrinsic::memset:
        return f.getArg(2)->getType()->isIntegerTy(64);
    default:
        return false;
    }
}

// A few attributes survive on values and LLVM reconstructs intrinsic
// declarations. Accept semantic facts, never a platform or ABI override.
inline bool attributes(AttributeList attrs) {
    for (auto group : attrs) for (auto a : group) {
        if (a.isStringAttribute()) return false;
        switch (a.getKindAsEnum()) {
        case Attribute::NonNull: case Attribute::Alignment: case Attribute::Captures:
        case Attribute::Dereferenceable: case Attribute::DereferenceableOrNull:
        case Attribute::NoAlias: case Attribute::NoUndef: case Attribute::Range:
        case Attribute::ReadOnly: case Attribute::ReadNone: case Attribute::WriteOnly:
        case Attribute::Writable: case Attribute::NoFPClass: case Attribute::Initializes:
        case Attribute::DeadOnUnwind: case Attribute::DeadOnReturn: case Attribute::NoFree:
        case Attribute::NoUnwind: case Attribute::NoSync: case Attribute::NoCallback:
        case Attribute::NoCreateUndefOrPoison: case Attribute::Memory: case Attribute::ImmArg:
        case Attribute::WillReturn: case Attribute::Speculatable: case Attribute::MustProgress:
            break;
        default:
            return false;
        }
    }
    return true;
}

inline bool ordinary(const GlobalObject &g) {
    return !g.hasComdat() && !g.hasSection() && !g.hasMetadata() && !g.getAddressSpace() &&
           g.getDLLStorageClass() == GlobalValue::DefaultStorageClass;
}

inline bool constant(const Constant &c) {
    if (!storage(c.getType())) return false;
    if (isa<ConstantInt, ConstantFP, ConstantPointerNull, ConstantDataArray,
            ConstantAggregateZero, UndefValue, GlobalVariable>(c)) return true;
    if (auto *expr = dyn_cast<ConstantExpr>(&c)) {
        auto *gep = dyn_cast<GEPOperator>(expr);
        if (!gep || !storage(gep->getSourceElementType())) return false;
    } else if (!isa<ConstantArray>(c)) return false;
    for (const Use &u : c.operands()) if (!constant(*cast<Constant>(u.get()))) return false;
    return true;
}

inline bool instruction(const Instruction &i) {
    if (i.hasMetadata() || i.isAtomic() || i.isVolatile() ||
        (!i.getType()->isVoidTy() && !scalar(i.getType(), true))) return false;
    if (auto *call = dyn_cast<CallBase>(&i)) {
        const Function *callee = call->getCalledFunction();
        if (!isa<CallInst>(i) || !callee || call->hasOperandBundles() || call->isMustTailCall() ||
            call->getCallingConv() != callee->getCallingConv() ||
            call->getFunctionType() != callee->getFunctionType() || !attributes(call->getAttributes()))
            return false;
    } else if (auto *gep = dyn_cast<GetElementPtrInst>(&i)) {
        if (!storage(gep->getSourceElementType())) return false;
    } else if (auto *a = dyn_cast<AllocaInst>(&i)) {
        if (!storage(a->getAllocatedType()) || a->isUsedWithInAlloca() || a->isSwiftError()) return false;
    } else if (isa<PtrToIntInst, IntToPtrInst, AddrSpaceCastInst>(i) ||
               !(i.isUnaryOp() || i.isBinaryOp() || i.isCast() ||
                 isa<CmpInst, LoadInst, StoreInst, SelectInst, PHINode, ReturnInst, BranchInst,
                     SwitchInst, FreezeInst, UnreachableInst>(i))) return false;
    for (const Use &u : i.operands()) {
        if (isa<BasicBlock>(u.get())) continue;
        if (auto *call = dyn_cast<CallBase>(&i); call && call->isCallee(&u)) continue;
        if (!scalar(u->getType(), true)) return false;
        if (auto *c = dyn_cast<Constant>(u.get()); c && !constant(*c)) return false;
    }
    return true;
}

inline std::string validate(const Module &m) {
    if (!envelope(m)) return "bad carrier triple, layout or ABI marker";
    if (!m.alias_empty() || !m.ifunc_empty() || !m.getModuleInlineAsm().empty())
        return "alias, indirect function or module assembly";
    for (const auto &g : m.globals()) {
        if (!ordinary(g) || !g.hasPrivateLinkage() || !g.isConstant() || g.isThreadLocal() ||
            g.isExternallyInitialized() || !g.hasInitializer() || g.getAttributes().hasAttributes() ||
            !constant(*g.getInitializer())) return "invalid global " + g.getName().str();
    }
    unsigned exports = 0;
    for (const auto &f : m) {
        bool local = f.hasLocalLinkage(), internal = local || f.isIntrinsic();
        auto name = f.getName();
        if (!ordinary(f) || f.isVarArg() || f.hasGC() || f.hasPersonalityFn() ||
            f.hasPrefixData() || f.hasPrologueData() || !attributes(f.getAttributes()) ||
            (f.getCallingConv() != CallingConv::C && !(local && f.getCallingConv() == CallingConv::Fast)) ||
            (!f.getReturnType()->isVoidTy() && !scalar(f.getReturnType(), internal)))
            return "unsupported signature or attributes in " + name.str();
        for (auto &arg : f.args()) if (!scalar(arg.getType(), internal)) return "invalid argument in " + name.str();
        if (f.isDeclaration()) {
            if (!intrinsic(f)) return "external or target function " + name.str();
            continue;
        }
        if (!local) {
            if (!f.hasExternalLinkage() || !f.hasDefaultVisibility() || name.empty() ||
                isDigit(name.front()) || name.find_first_not_of(
                    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") != StringRef::npos)
                return "invalid export " + name.str();
            ++exports;
        }
        for (const Instruction &i : instructions(f))
            if (!instruction(i)) return "unsupported " + std::string(i.getOpcodeName()) + " in " + name.str();
    }
    return exports ? "" : "no exported functions";
}

} // namespace cutrans::portable
