//! One place that turns a failure into a sentence. A page may add which file
//! or object was involved, but never keeps a second translation of its own.
const std = @import("std");
const S = []const u8;

/// Say what happened and, when there is one, the next step. Unlisted errors
/// keep their identifier so a report can still be traced to the code.
pub fn describe(err: anyerror) S {
    return switch (err) {
        // Environments and saving
        error.EnvironmentBusy => "这个环境正由另一个程序使用",
        error.InvalidEnvironmentName => "名称不能为空，也不能包含斜杠",
        error.InvalidEnvironment => "这个文件夹不是有效的环境",
        error.InvalidComposition => "这份合成的文字格式不对",
        error.IncompleteValues => "合成缺少字段，请按插件的声明补齐",
        error.UnknownRootFormat => "大文件夹是别的版本建的",
        error.AmbiguousEnvironment => "文件夹里不止一个环境，请直接选其中一个",
        error.PathAlreadyExists => "已经有同名的项目，请换个名称",
        error.FileNotFound => "找不到文件或上级文件夹",
        error.AccessDenied, error.PermissionDenied => "没有权限读写这个位置",
        error.NoSpaceLeft => "磁盘空间不足",
        error.IsDir => "这里需要文件，选中的是文件夹",
        error.ExpectedAbsolutePath => "请选择文件，或填写以 / 开头的完整路径",
        error.ExpectedRegularFile => "只能导入普通文件",
        error.SameEnvironment => "来源和目标是同一个环境",
        error.InvalidFolderName => "请输入分组名称",
        // Personal editing views
        error.StaleView => "视图已被修改，请核对后重试。有文本草稿时，可先复制再重新读取",
        error.InvalidViewName => "视图名和文件名不能为空，文件名不能包含斜杠",
        error.ViewExists => "已有同名视图，请换个名称，或在协作视图菜单中切换",
        error.ViewFileExists => "已有同名视图文件，请另取文件名",
        error.ViewFileChanged => "视图文件已被其他程序改动。请另存以保留两份内容",
        error.ViewFileInUse => "这份文件已在自动保存。请切换到原视图，或打开副本",
        error.InvalidViewFile => "视图文件的格式不正确",
        error.TemplateIsCopy => "模板只能作为副本加载，请点“打开副本”",
        error.WrongEnvironment => "视图属于另一个环境，请使用对应环境或加载通用模板",
        error.UnsavedEnvironment => "请先保存这个临时空间，再设置继续编辑",
        error.UnboundView => "请先保存并启用自动更新",
        error.MissingView => "找不到视图，请重新选择",
        error.ViewBusy, error.GestureInProgress => "视图正在编辑中，请等这一笔完成后重试",
        // Editing
        error.StaleRevision => "内容刚刚有了变化，请重试",
        error.Conflict => "同一处被别的窗口改过，请核对后重试",
        error.StaleInput, error.StaleJob => "计算用到的内容已改变，请重新计算",
        error.RebindRequired => "上级或来源已变，请重新选择子项",
        error.RequiredSelection => "必选项还没选",
        error.RequiredReference => "必填的来源或素材还没选",
        error.DanglingLocal => "选中的对象已不在列表里，请重新选择",
        error.DanglingMember => "来源里没有这一项了，请重新选择",
        error.DisconnectedMember => "请先选择来源，再选其中一项",
        error.MissingComposition => "合成不存在，或仍被其他合成引用",
        error.ReferencedComposition => "其他合成还在引用它，请先改掉那些引用",
        error.MissingAsset => "素材已丢失，或仍被合成引用",
        error.MissingTarget => "选中的对象已被删除",
        error.ReferenceCycle => "这样会让合成绕一圈引用到自己",
        error.HierarchyCycle => "这项会通过上级再次指向自己",
        error.ReferenceDepth => "引用的层数太多",
        error.ProjectionMismatch => "来源的类型对不上",
        error.UnknownRequestField => "这份投影不接受这个请求字段",
        error.EmptyTitle => "名称不能为空",
        error.BelowMinimum => "数值小于允许的下限",
        error.AboveMaximum => "数值大于允许的上限",
        error.OutOfRange => "数值超出允许的范围",
        error.ArrayLengthOutOfBounds => "列表的数量超出允许的范围",
        error.NotInEnum => "不是可选的选项",
        error.UnknownField => "包含这个插件不认识的字段",
        error.UnknownScale => "不认识的数值刻度",
        error.InvalidLogRange => "对数刻度需要大于零的下限和有限的上限",
        error.ExpectedNumber => "这里需要数字",
        error.ExpectedInteger => "这里需要整数",
        error.ExpectedObject => "这里需要 JSON 对象",
        error.SyntaxError, error.UnexpectedEndOfInput => "JSON 格式不完整或有误",
        error.InvalidCharacter, error.InvalidTime, error.InvalidNumber => "请输入有效的数字",
        error.PluginValidationFailed => "插件不接受这组参数",
        error.NoUndo => "没有可以撤销的操作",
        error.NoRedo => "没有可以重做的操作",
        // Plugins
        error.MissingPackage => "缺少需要的插件，请到「插件」页安装",
        error.MissingConnection => "还缺少合成输入，请先选择来源",
        error.MissingService => "缺少对应服务，请到插件页安装或启用",
        error.InvalidWorkspace => "界面插件返回的布局无效，请检查或更换提供者",
        error.InvalidCanvasBounds => "画布插件返回的显示范围无效",
        error.ProviderChanged => "插件已更新，正在重新载入",
        error.PluginDisabled => "这个插件已停用，可在「插件」页重新启用",
        error.MissingProvider => "请先选择一个提供者",
        error.UnavailableProvider => "提供者不可用，请检查安装和启用状态或重新选择",
        error.InvalidCapabilityEntry, error.InvalidCapabilitySignature => "提供者的函数与能力声明不一致",
        error.UndeclaredCapability => "当前动作未声明此能力",
        error.NoPluginEntry => "这个包由其他插件调用，没有单独的启停入口",
        error.SettingsBusy => "其他窗口正在保存设置，请稍后重试",
        error.MissingDependency => "缺少它依赖的插件",
        error.UnknownFormat, error.MissingCollection, error.InvalidPublication => "和已装的其他插件版本配不上，请把相关插件一起更新",
        error.PackageDigestMismatch => "这个环境用的插件版本没有装",
        error.PackageVersionDiffers => "两个环境用的是这个插件的不同版本，不能直接复制",
        error.PackageInEnvironments => "这些环境还在用它",
        error.PackageFileChanged => "插件的附带文件缺失或被改动过",
        error.MissingReceipt, error.InvalidReceipt => "插件文件夹里没有有效的收据",
        error.PackageInUse => "这个插件仍在使用中",
        error.PackageInHistory => "历史记录还在用这个插件，请先关闭相关空间",
        error.PackageInJob => "后台任务还在用这个插件",
        error.DuplicateFormat => "它声明的格式已由另一个插件提供",
        error.WrongAbi => "这个插件是给其他版本的 Cutrans 打包的",
        error.InvalidBitcode => "这个插件不能在这台电脑上运行",
        error.InvalidArchive, error.InvalidBase64, error.DigestMismatch => "插件文件不完整或已损坏",
        error.ExpectedCti => "请选择扩展名为 .cti 的插件",
        error.NoPluginFiles => "这个文件夹里没有 .cti 插件",
        error.PluginFailed => "插件没能算出结果",
        // Installation and online/local catalogues
        error.DownloadInProgress => "安装或刷新还在进行，请等它完成或先取消",
        error.MissingRepositorySource => "请选择本地仓库，或输入仓库网址",
        error.InvalidRepositorySource, error.InvalidHttpUrl => "请填写完整的仓库网址或文件夹绝对路径",
        error.InvalidRepository, error.InvalidDigest, error.InvalidPartSize, error.InconsistentPart => "仓库目录不完整，请刷新或更换仓库",
        error.PackageNotInRepository, error.MissingPackageVersion => "仓库中没有所需的插件版本，请刷新或更换仓库",
        error.RepositoryDetailsUnavailable => "读不到安装清单，请检查仓库是否完整",
        error.UnsupportedPlatform => "这个插件版本不支持当前系统",
        error.DependencyCycle => "插件依赖形成循环，无法安装",
        error.NotEnoughSpace => "磁盘空间不足，请腾出空间再安装",
        error.HttpLibraryUnavailable, error.HttpOptionFailed => "网络组件启动失败，可改用本地仓库",
        error.HttpTransfer, error.HttpResponse, error.RangeUnavailable, error.UnavailableObject => "下载中断，请检查网络或更换仓库后重试",
        error.HttpNotFound => "仓库中找不到文件，请核对地址后刷新",
        error.FileDigestMismatch, error.MetadataMismatch, error.PartDigestMismatch, error.MismatchedDependencies => "文件和仓库清单不一致，请刷新或更换仓库",
        // Playback and tasks
        error.NoLocation => "当前位置无法沿这条引用同步",
        error.AmbiguousLocation => "这个位置对应多个结果，无法自动跟随",
        error.StaleReference => "引用已改指，请重新选择播放来源",
        error.StaleNavigation => "引用路径已经改变，请重新选择播放来源",
        error.PlaybackStopped => "这次播放已结束",
        error.NoAudio => "这份合成没有声音",
        error.AmbiguousPlayer => "有多个播放器都能播放，请先用上方的视图菜单选一个",
        error.UnsupportedChannelLayout => "预听只支持单声道和立体声",
        error.AudioOutputUnavailable, error.AudioOutputInit, error.AudioOutputStart, error.AudioOutputFormat => "打不开声音输出设备",
        error.UnsupportedTransport => "这种结果需要用播放器查看",
        error.InvalidRequestSize => "画面尺寸太大",
        error.Cancelled => "已取消",
        error.JobNotReady => "结果还没算好",
        error.DuplicateJob => "同样的任务已经在运行",
        else => @errorName(err),
    };
}

/// A failure deep in a chain arrives as "ct.a ct_render ct.b ct_draw reason".
/// People need the last part. The rest stays available to MCP callers.
pub fn reason(detail: S) S {
    var rest = std.mem.trim(u8, detail, &std.ascii.whitespace);
    while (true) {
        const first = std.mem.indexOfScalar(u8, rest, ' ') orelse return rest;
        const next = std.mem.trimStart(u8, rest[first..], " ");
        if (!std.mem.startsWith(u8, next, "ct_")) return rest;
        const end = std.mem.indexOfScalar(u8, next, ' ') orelse return "";
        rest = std.mem.trimStart(u8, next[end..], " ");
    }
}

/// The host's own detail comes second. It often names the row or the file.
pub fn message(a: std.mem.Allocator, err: anyerror, detail: S) S {
    const text = describe(err);
    const extra = reason(detail);
    // The author already wrote a sentence for this very case.
    if ((err == error.PluginFailed or err == error.PluginValidationFailed) and extra.len != 0) return extra;
    if (extra.len == 0 or std.mem.eql(u8, extra, @errorName(err))) return text;
    return a.print("{s}。{s}", .{ text, extra }) catch text;
}

test "a known failure reads as a sentence and an unknown one keeps its name" {
    try std.testing.expectEqualStrings("没有可以撤销的操作", describe(error.NoUndo));
    try std.testing.expectEqualStrings("请先选择来源", message(std.testing.allocator, error.PluginFailed, "ct.a/main ct_draw ct.b ct_render 请先选择来源"));
    try std.testing.expectEqualStrings("SomethingNew", describe(error.SomethingNew));
    try std.testing.expectEqualStrings("这份合成没有声音", message(std.testing.allocator, error.NoAudio, " NoAudio "));
}
