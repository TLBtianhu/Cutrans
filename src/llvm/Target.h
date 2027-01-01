#pragma once
#include <llvm/ADT/StringMap.h>
#include <llvm/ADT/StringSet.h>
#include <llvm/Config/llvm-config.h>
#include <llvm/ExecutionEngine/Orc/JITTargetMachineBuilder.h>
#include <llvm/IR/Module.h>
#include <llvm/MC/MCSubtargetInfo.h>
#include <llvm/MC/TargetRegistry.h>
#include <llvm/Support/TargetSelect.h>

namespace cutrans {

// Keep the process ABI separate from the file format used for portable IR.
// In particular, matching pointer sizes are not enough to mix OS ABIs.
inline bool compatible(const llvm::Triple &host, const llvm::Triple &input) {
    using llvm::Triple;
    if (input.getArch() != host.getArch() || input.getObjectFormat() != host.getObjectFormat() ||
        !input.isArch64Bit() || !input.isLittleEndian() || input.isArm64e())
        return false;
    if (host.isMacOSX())
        return input.isMacOSX() && input.getVendor() == Triple::Apple && input.isOSBinFormatMachO() &&
               input.getArch() == Triple::aarch64 && input.getEnvironment() == Triple::UnknownEnvironment;
    if (host.isOSLinux())
        return input.isOSLinux() && input.isOSBinFormatELF() &&
               (input.getArch() == Triple::aarch64 || input.getArch() == Triple::x86_64) &&
               host.getEnvironment() == Triple::GNU && input.getEnvironment() == Triple::GNU;
    return host.isOSWindows() && input.isOSBinFormatCOFF() && input.getArch() == Triple::x86_64 &&
           host.isWindowsMSVCEnvironment() && input.isWindowsMSVCEnvironment();
}

// One immutable description for versioning, inspection and compilation.
// TargetMachine itself is per compilation and never shared between threads.
struct NativeTarget {
    std::optional<llvm::orc::JITTargetMachineBuilder> builder;
    std::optional<llvm::DataLayout> layout;
    llvm::StringMap<bool> features;
    std::string baseline;
    std::string identity;

    NativeTarget() {
        using namespace llvm;
        if (InitializeNativeTarget() || InitializeNativeTargetAsmPrinter() ||
            InitializeNativeTargetAsmParser()) return;
        auto host = orc::JITTargetMachineBuilder::detectHost();
        if (!host) { consumeError(host.takeError()); return; }
        auto &triple = host->getTargetTriple();
        if (!compatible(triple, triple)) return;
        auto process = triple.str();
        // The Darwin process triple does not specify a macOS deployment target.
        // Native modules keep their own verified deployment version.
        if (triple.isMacOSX()) triple = Triple("arm64-apple-macosx14.0.0");
        baseline = triple.isMacOSX() ? "apple-m1" :
                   triple.getArch() == Triple::x86_64 ? "x86-64" : "generic";
        host->setRelocationModel(Reloc::PIC_);
        auto machine = host->createTargetMachine();
        if (!machine) { consumeError(machine.takeError()); return; }
        auto &tm = **machine;
        layout = tm.createDataLayout();
        if (!layout->isLittleEndian() || layout->getPointerSize() != 8) return;
        auto *cpu = tm.getMCSubtargetInfo();
        std::unique_ptr<MCSubtargetInfo> base(tm.getTarget().createMCSubtargetInfo(triple, baseline, ""));
        if (!cpu || !base) return;
        // Frontends emit negative features and CPU tuning knobs as well as
        // instructions. Both the platform ABI baseline and native CPU count.
        for (const auto &item : cpu->getAllProcessorFeatures())
            features[item.Key] = cpu->hasFeature(item.Value) || base->hasFeature(item.Value);
        // Zig's arm64 macOS baseline includes the extended cache ID format.
        // LLVM's Apple MC table omits it. Preserve the requested attribute.
        if (triple.isMacOSX()) features["ccidx"] = true;
        identity = "ct49-llvm" LLVM_VERSION_STRING "-O2-PIC-" CT_COMPILER_DIGEST "-" +
                   process + "-" + triple.str() + "-" + host->getCPU() + "-" +
                   host->getFeatures().getString() + "-" + layout->getStringRepresentation();
        builder = std::move(*host);
    }

    std::string validate(const llvm::Module &m) const {
        using namespace llvm;
        const auto &triple = m.getTargetTriple();
        if (!compatible(builder->getTargetTriple(), triple))
            return "Expected native target " + builder->getTargetTriple().str() + ", got " + triple.str();
        if (m.getDataLayoutStr().empty() || m.getDataLayout() != *layout)
            return "Mismatched native data layout: " + m.getDataLayoutStr();
        // Never silently drop a requested ISA. Validate each distinct feature
        // list once, even in large modules with thousands of functions.
        StringSet<> checked;
        for (const Function &f : m) {
            for (auto key : {"target-cpu", "tune-cpu"}) {
                if (!f.hasFnAttribute(key)) continue;
                auto cpu = f.getFnAttribute(key).getValueAsString();
                if (cpu != baseline && cpu != builder->getCPU() && cpu != "generic")
                    return "Unsupported CPU " + cpu.str() + " in " + f.getName().str();
            }
            if (!f.hasFnAttribute("target-features")) continue;
            auto list = f.getFnAttribute("target-features").getValueAsString();
            if (!checked.insert(list).second) continue;
            while (!list.empty()) {
                auto [item, rest] = list.split(',');
                auto it = features.find(item.substr(1));
                if (item.empty() || (item.front() != '+' && item.front() != '-') ||
                    it == features.end() || (item.front() == '+' && !it->second))
                    return "Unsupported native target feature " + item.str() + " in " + f.getName().str();
                list = rest;
            }
        }
        return {};
    }
};

inline const NativeTarget &native() {
    static const NativeTarget target;
    return target;
}

} // namespace cutrans
