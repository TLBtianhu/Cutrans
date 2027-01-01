"""Specialize the pinned LLD 22.1.8 Darwin driver for native links.

Cutrans has already optimized the bitcode and generated an object before this
stage. Don't register every LLVM target or pull in a duplicate LTO pipeline.
Reject bitcode at the input boundary instead of silently ignoring it.
"""
from pathlib import Path


def replace_region(file, start, end, replacement):
    path = Path(file)
    content = path.read_text(encoding="utf-8")
    if content.count(start) != 1:
        raise ValueError(f"Unexpected upstream source in {file}")
    a = content.index(start)
    b = content.index(end, a + len(start))
    path.write_text(content[:a] + replacement + content[b:], encoding="utf-8")


replace_region(
    "MachO/Driver.cpp", "// This function is called on startup. We need this for LTO",
    "// Replaces common symbols", """// Cutrans modification. The input is already compiled.
static void initLLVM() {}
static bool compileBitcodeFiles() {
  return false;
}

""")
replace_region(
    "MachO/InputFiles.cpp",
    "  this->archiveName = std::string(archiveName);\n"
    "  this->compatArch = compatArch;\n"
    "  std::string path = mb.getBufferIdentifier().str();",
    "std::string macho::replaceThinLTOSuffix",
    """  // Cutrans modification. This step accepts native Mach-O only.
  fatal("expected a native Mach-O object, received LLVM bitcode");
}
void BitcodeFile::parse() { fatal("unexpected LLVM bitcode"); }
void BitcodeFile::parseLazy() { fatal("unexpected LLVM bitcode"); }

""")
Path("MachO/LTO.cpp").unlink()
