// Build in the managed scratch directory. Only the optional Apple translation
// service is shared with Linux. No NIC, disks or host directories are attached.
#import <Virtualization/Virtualization.h>

static void fail(NSError *error) {
    fprintf(stderr, "%s\n", error.description.UTF8String);
    exit(1);
}

@interface Monitor : NSObject <VZVirtualMachineDelegate>
@end
@implementation Monitor
- (void)guestDidStopVirtualMachine:(VZVirtualMachine *)vm { exit(0); }
- (void)virtualMachine:(VZVirtualMachine *)vm didStopWithError:(NSError *)error {
    fail(error);
}
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 4) return 2;
        VZLinuxBootLoader *linux = [[VZLinuxBootLoader alloc]
            initWithKernelURL:[NSURL fileURLWithPath:@(argv[1])]];
        linux.initialRamdiskURL = [NSURL fileURLWithPath:@(argv[2])];
        linux.commandLine = @"console=hvc0 quiet loglevel=2 panic=1 reboot=t";
        VZVirtualMachineConfiguration *config = [VZVirtualMachineConfiguration new];
        config.bootLoader = linux;
        config.CPUCount = 2;
        config.memorySize = 2ULL << 30;
        config.networkDevices = @[];
        config.entropyDevices = @[[[VZVirtioEntropyDeviceConfiguration alloc] init]];
        VZVirtioConsoleDeviceSerialPortConfiguration *serial =
            [[VZVirtioConsoleDeviceSerialPortConfiguration alloc] init];
        serial.attachment = [[VZFileHandleSerialPortAttachment alloc]
            initWithFileHandleForReading:nil
            fileHandleForWriting:NSFileHandle.fileHandleWithStandardOutput];
        config.serialPorts = @[serial];
        NSError *error = nil;
        if (strcmp(argv[3], "x86_64") == 0) {
            VZVirtioFileSystemDeviceConfiguration *rosetta =
                [[VZVirtioFileSystemDeviceConfiguration alloc] initWithTag:@"rosetta"];
            rosetta.share = [[VZLinuxRosettaDirectoryShare alloc] initWithError:&error];
            if (!rosetta.share) fail(error);
            config.directorySharingDevices = @[rosetta];
        }
        if (![config validateWithError:&error]) fail(error);
        static VZVirtualMachine *vm;
        static Monitor *monitor;
        vm = [[VZVirtualMachine alloc] initWithConfiguration:config];
        monitor = [Monitor new];
        vm.delegate = monitor;
        [vm startWithCompletionHandler:^(NSError *err) {
            if (err) fail(err);
        }];
        [NSRunLoop.mainRunLoop run];
        return 1;
    }
}
