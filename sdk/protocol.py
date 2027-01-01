"""Cutrans public tool signatures and reference-location wire format.

No build dependency in the runtime. Authors can inspect a tool offline with
python3 -B protocol.py locate and compare it directly to MCP tools/list.
"""
import argparse
import json
from pathlib import Path


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def record(fields, required=(), **constraints):
    return dict(type="object", properties=fields, required=list(required),
                additionalProperties=False, **constraints)


TEXT = dict(type="string")
BOOL = dict(type="boolean")
OBJECT = dict(type="object")
NUMBER = dict(type="number")
ID = dict(type="integer", minimum=1, maximum=9007199254740991)
REV = dict(type="integer", minimum=0)
SIZE = dict(type="integer", minimum=1, maximum=2147483647)
REF_LOCATE = dict(type="string", enum=["identity", "origin", "custom"],
                  description="原样传递位置、明确使用空位置或调用插件。省略时只打开来源。")
REF_FIELDS = ["format", "required", "locate"]
MEMBER = record({
    "collection": dict(type="string", pattern=r"^[A-Za-z][A-Za-z0-9_]*$", description="投影的公开集合名"),
    "key": dict(type="string", pattern=r"^[A-Za-z0-9_-]{1,64}$", description="集合内的稳定 $id"),
}, ["collection", "key"], description="当前侧投影的成员，集合和键都要给出。反查时两侧对调。")
COORDINATE = dict(OBJECT, description="插件定义的位置对象。未指定时，导航沿用当前层的位置，独立试查传空对象。")
LOCATION = record({
    "position": COORDINATE,
    "reverse": dict(BOOL, default=False, description="按来源的位置反查引用者。"),
    "anchor": dict(OBJECT, description="进入时引用者的位置，供映射函数选择解。"),
    "branch": dict(TEXT, minLength=1, pattern=r"^[^\u0000]+$", description="分支的稳定标识。"),
    "member": MEMBER,
})
POSITION = record({
    "position": dict(OBJECT, description="映射到对侧的位置。数据的单位、维度和约束由插件解释。"),
    "branch": LOCATION["properties"]["branch"],
    "label": dict(TEXT, minLength=1, pattern=r"^[^\u0000]*[^\u0000\u0009-\u000D ][^\u0000]*$",
                  description="显示标题，可重复。不用于反查。"),
    "member": MEMBER,
    "confirm": dict(BOOL, description="只有一个候选时也需调用者显式选择，例如定格段没有唯一反解。"),
}, ["position"])
CHOICE = dict(type="integer", minimum=0, description="候选序号，从 0 开始。用查询时的 revision。")
ENTER = record({
    **LOCATION["properties"],
    "reverse": dict(LOCATION["properties"]["reverse"], const=False),
    "choice": CHOICE,
    "openOnly": dict(BOOL, default=False, description="只打开，跳过映射。"),
}, allOf=[{"not": dict(required=["openOnly", "choice"], properties={"openOnly": {"const": True}})}])
BACK_OPTIONS = {"choice": CHOICE, "position": COORDINATE}
BACK = record({
    "sync": dict(BOOL, default=False, description="随来源位置返回。省略时回到原位。"),
    **BACK_OPTIONS,
}, allOf=[{"anyOf": [
    dict(required=["sync"], properties={"sync": {"const": True}}),
    {"not": {"anyOf": [dict(required=[k]) for k in BACK_OPTIONS]}},
]}])
REQUESTS = {"locate": LOCATION, "nav.enter": ENTER, "nav.back": BACK}

PATCH = record({"op": dict(TEXT, enum=["add", "remove", "replace"]), "path": TEXT, "value": {}},
               ["op", "path"])
CHANGES = dict(type="array", items=PATCH)
ALIAS = dict(TEXT, pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
TARGET = dict(oneOf=[ID, ALIAS])
STEP = dict(oneOf=[
    record({"op": {"const": "create"}, "as": ALIAS, "plugin": TEXT, "title": TEXT,
            "values": dict(OBJECT, description="引用字段可以用 {\"$ref\":\"名称\"} 指向本次创建的合成。")},
           ["op", "as", "plugin"]),
    record({"op": {"const": "copy"}, "as": ALIAS, "from": ID, "title": TEXT}, ["op", "as", "from"]),
    record({"op": {"const": "patch"}, "id": TARGET, "patches": CHANGES}, ["op", "id", "patches"]),
    record({"op": {"const": "rebind"}, "id": TARGET, "path": TEXT, "from": ID, "to": TARGET},
           ["op", "id", "path", "from", "to"]),
])
EDIT = record({"id": ID, "values": OBJECT, "patches": CHANGES}, ["id"],
              oneOf=[dict(required=["values"]), dict(required=["patches"])])
VIEW_KEY = dict(TEXT, minLength=1, pattern=r"^[^\u0000]+$")
VIEW_NAME_PATTERN = r"[A-Za-z][A-Za-z0-9_.-]{0,179}"
VIEW_INSTANCE = record({
    "type": dict(TEXT, pattern=f"^{VIEW_NAME_PATTERN}/{VIEW_NAME_PATTERN}$",
                 description="声明 viewTypes 的包名和本地类型键，以 / 分隔。"),
    "value": dict(OBJECT, description="交给对应 viewTypes 的 Schema 校验，整体替换该实例的值。"),
}, ["type", "value"])
VIEW_FIELDS = {
    "observer": dict(VIEW_KEY, description="空间中的观察者，多个入口可显式挂接。"),
    "viewId": dict(VIEW_KEY, description="观察者名下的视图标识。"),
    "id": dict(REV, maximum=ID["maximum"], description="当前目标合成，0 为空白。"),
    "position": dict(OBJECT, description="本层的当前位置。由使用者和引用映射解释，整体替换。"),
    "focus": record({
        "path": dict(TEXT, pattern=r"^(?:/.*)?$", description="当前目标内的稳定列表路径。"),
        "keys": dict(type="array", items=VIEW_KEY, uniqueItems=True, description="该列表内的稳定对象键。"),
    }, ["path", "keys"], description="本层的对象焦点，路径和键一起替换。"),
    "states": dict(OBJECT, propertyNames=dict(pattern=f"^{VIEW_NAME_PATTERN}$"),
                   additionalProperties=VIEW_INSTANCE, description="按实例名合并。省略的实例不变，已用的实例名不能换类型。"),
    "generation": dict(ID, description="上次读取的视图版本，与作品修订独立。"),
}
VIEW_STATE = "id position focus states"
MONITOR_FIELDS = {
    "editor": dict(TEXT, pattern=f"^{VIEW_NAME_PATTERN}/{VIEW_NAME_PATTERN}$",
                   description="提供监听的完整编辑器标识，写作包名/编辑器键。"),
    "observer": VIEW_FIELDS["observer"],
    "viewId": VIEW_FIELDS["viewId"],
}
TARGET_FIELDS = "key action x y w h label unit value".split()
TARGET_COUNT_RULE = {"not": {"required": ["count", "limit"],
                            "properties": {"count": {"const": False}, "limit": {"const": 0}}}}
TARGET_QUERY = record({
    "key": dict(VIEW_KEY, description="完整图内键，精确匹配。"),
    "action": dict(VIEW_KEY, description="编辑器给出的动作名，精确匹配。"),
    "offset": dict(REV, maximum=ID["maximum"], default=0, description="跳过过滤后的前几项。"),
    "limit": dict(REV, maximum=256, default=64, description="每页最多返回几项，0 只要计数。"),
    "fields": dict(type="array", items=dict(TEXT, enum=TARGET_FIELDS), minItems=1, uniqueItems=True,
                   description="只取指定列，可选 key、action、x、y、w、h、label、unit、value。省略取全部已发布的列。"),
    "count": dict(BOOL, default=True, description="是否取精确匹配总数 targetCount。若只想逐页找目标，设为 false。"),
    "cursor": dict(VIEW_KEY, description="沿用本帧、区域、key 和 action，传回上页的 nextTargetCursor。不能同时传 offset。"),
}, allOf=[{"not": {"required": ["cursor", "offset"]}},
          {"not": {"required": ["cursor", "limit"], "properties": {"limit": {"const": 0}}}},
          TARGET_COUNT_RULE],
    description="筛选这张图上的目标。矩形始终在原图坐标系。用 frame.targets 或同一点的 frame.point 续读。")
TARGET_FIRST = {**TARGET_QUERY, "properties": {k: v for k, v in TARGET_QUERY["properties"].items() if k != "cursor"},
                "allOf": [TARGET_COUNT_RULE]}
INSTANCE_PAGE = record({
    "provider": dict(TEXT, pattern=f"^{VIEW_NAME_PATTERN}$", description="精确匹配实例所属的提供包名。"),
    "instance": dict(ID, description="精确匹配本进程内的实例号。"),
    "after": dict(REV, maximum=ID["maximum"], default=0, description="只读号码大于此值的实例。续页传上次的 entryPage.nextAfter。"),
    "limit": dict(type="integer", minimum=1, maximum=256, default=64, description="本页最多返回的实例数。"),
})
FIELDS = {
    "instances": dict(TEXT, enum=["all"], description="指定 all 时附带全部实例明细。省略只返回摘要。"),
    "steps": dict(type="array", minItems=1, items=STEP),
    "output": dict(TEXT, minLength=1, description="纯导出的目标目录绝对路径，父目录须存在，目标须尚未创建。"),
    "includeBefore": dict(BOOL, description="试算时同时交付改动前的内容，供原位对照。"),
    "compare": dict(BOOL, description="同时对照提交前后这个请求的结果摘要。"),
    "target": dict(ID, description="试算的下游合成，省略时观察被改动的合成。"),
    "document": dict(OBJECT, description="单个现场文档。只包含持久数据。"),
    "token": dict(TEXT, minLength=1, description="view.read 返回的单个现场版本，包含私有设置。"),
    "entry": dict(VIEW_KEY, description="此视图内的稳定现场名。"),
    "entries": dict(type="array", items=VIEW_KEY, minItems=1, uniqueItems=True),
    "via": dict(BOOL, description="按本次完整的引用路径绑定。省略时按目标绑定。"),
    "unbind": BOOL,
    "profile": dict(VIEW_KEY, description="本机恢复记录名，默认 local。"),
    "mapping": dict(OBJECT, additionalProperties=ID, description="源合成号到本环境新合成号的完整映射。"),
    **dict.fromkeys("autosave template replace".split(), BOOL),
    "items": dict(type="array", items=record({"observer":VIEW_KEY,"viewId":VIEW_KEY}, ["observer","viewId"])),
    "changes": dict(type="array", minItems=1, items=record(
        {"observer":VIEW_KEY,"viewId":VIEW_KEY,"token":VIEW_KEY,"entry":VIEW_KEY,"patches":CHANGES},
        ["observer","viewId","token","patches"])),
    "targetQuery": TARGET_QUERY,
    "result": dict(ID, description="observe 分段交付的只读结果编号。"),
    "valueRange": record({
        "offset": dict(REV, maximum=ID["maximum"], default=0, description="缩进 JSON 的 UTF-8 字节起点，须在字符边界。"),
        "limit": dict(type="integer", minimum=4, maximum=65536, default=16384, description="本段的字节上限，末尾保留完整字符。"),
    }, description="对值投影按范围交付文字，续读用 value.read，用完后以 value.release 归还。"),
    **dict.fromkeys("path environment space plugin title name action from digest collection editor player observer viewId session job slot".split(), TEXT),
    **dict.fromkeys("settings values args request".split(), OBJECT),
    **dict.fromkeys("id current observation frame".split(), ID),
    "waitReady": dict(BOOL, default=True, description="为 false 时提交后立即返回，可在准备期间查询和停止。"),
    "lengthFrames": dict(SIZE, description="定长试听的内容帧数，按 48000 Hz 计。省略时连续播放，停止可随时取消。"),
    "level": dict(TEXT, enum=["warning","critical"], description="warning 收缩闲置实例，critical 清理闲置并回收可丢弃的结果。"),
    "demandTarget": dict(TEXT, minLength=1, maxLength=128, description="同一视图内可替换的显示位置。仅 latest 可用，最长 128 个 UTF-8 字节。"),
    "demand": dict(TEXT, enum=["exact","latest"], default="exact", description="latest 要求显式非空 observer 和 viewId。相同视图及目标的后一次可替换等待中的前一次。"),
    "appearance": dict(TEXT, enum=["light", "dark"], description="仅在指定 editor 时可用。只影响辅助图。"),
    "delivery": record({
        "maxWidth": SIZE,
        "crop": record(dict(x=REV, y=REV, width=SIZE, height=SIZE), ["x","y","width","height"]),
        "encoding": dict(TEXT, enum=["png","rgba","none","file"], default="png"),
        "path": dict(TEXT, description="file 使用不存在的本地绝对路径。"),
    }, oneOf=[dict(required=["encoding","path"],properties={"encoding":{"const":"file"}}),
              {"not":{"anyOf":[dict(required=["path"]),dict(required=["encoding"],properties={"encoding":{"const":"file"}})]}}]),
    **dict.fromkeys("silent preview includePackages force enabled autoConnect stats".split(), BOOL),
    **dict.fromkeys("x y t".split(), NUMBER),
    **dict.fromkeys("ids roots".split(), dict(type="array", items=ID)),
    "paths": dict(type="array", items=TEXT, minItems=1),
    "revision": dict(REV, description="读取时的基准修订号。"),
    "sourceRevision": REV,
    "references": BOOL,
    "metadataOnly": dict(BOOL, description="只取所指合成的标题、插件名、编号和修订。不可带非空 path。"),
    "rebind": record({"id": ID, "path": TEXT, "from": ID}, ["id", "path", "from"],
                     description="从本修订的 from 合成生成副本，仅改指 id 的一个 ref 字段。"),
    "pressure": dict(NUMBER, minimum=0, maximum=1),
    "includeValues": dict(BOOL, default=False, description="本次按下或拖动需要读取完整合成草稿时开启。仅选中或看图时省略。"),
    "phase": dict(TEXT, enum=["down", "drag", "up", "cancel"]),
    "query": record({"keys": dict(type="array", items=TEXT), "parent": TEXT,
                     "field": TEXT, "from": NUMBER, "until": NUMBER}),
    "edits": dict(type="array", items=EDIT, minItems=1),
    "patches": CHANGES,
    "service": dict(VIEW_KEY, description="安装表中的服务标识。"),
    "input": dict(description="服务约定的任意 JSON 值。"),
    **{k: v for k, v in VIEW_FIELDS.items() if k not in ("id", "observer", "viewId")},
}

# Each declaration gives the tool name, required fields, optional fields and meaning.
SIGNATURES = [
    ("service.list", "", "service", "services 列出可用服务，providers 另列每个提供包的启用、可用、选中状态和错误。无需打开编辑空间。"),
    ("service.call", "service input", "name", "调用已安装服务，可用 name 指定提供包。返回对象的 value 字段为服务结果。"),
    ("runtime.prepare", "space id", "request player revision", "异步准备指定合成的代码。显式传 request 时按该请求预热一次，可查进度或取消。"),
    ("runtime.resources", "", "instances", "只读查询本进程的实例、内存、缓存和音频设备摘要。instances 传对象按页查明细，传 all 取完整报告。"),
    ("runtime.trim", "", "level instances", "省略 level 时销毁本进程闲置实例并请求关闭空闲音频设备。也可按压力级别回收。返回本次回收结果与资源摘要，可用 instances 指定 all 附带全部明细。"),
    ("locate", "space id path", "request revision", "按引用的稳定路径查询来源和位置。request.member 用公开集合与成员键定位。不切换视图。"),
    ("nav.enter", "space id path", "request revision observer viewId", "通过指定 ref 进入来源，保存原视图。request 传 position 和可选的 choice 候选序号。"),
    ("nav.back", "space", "request revision observer viewId", "回上层原位置。要跟随子层游标，在 request 传 sync=true 和可选的 position。"),
    ("nav.state", "space", "observer viewId", "查看当前观察视图的导航状态。"),
    ("nav.clear", "space", "observer viewId", "清除此观察视图的导航历史。"),
    ("plugin.set", "plugin enabled", "", "在本机启用或停用插件入口，保留已有作品的运算依赖。"),
    ("repository.refresh", "", "path", "在后台刷新可下载目录，path 可指定本地目录或仓库地址。"),
    ("repository.list", "", "", "列出可下载的软件包。"),
    ("download.start", "", "plugin digest path paths environment", "后台安装插件或本地包，也可以按环境补齐依赖。"),
    ("download.status", "", "", "检查下载安装的进度和结果。"),
    ("download.cancel", "", "", "取消正在进行的下载。"),
    ("create.plan", "space plugin", "current values revision", "按 Schema 试配连接，可传 current 优先使用的来源号。返回创建参数，不发号。"),
    ("env.status", "space", "", "读取内存修订、落盘修订及保存错误。"),
    ("env.flush", "space", "", "等待当前环境的内存修改持久化。"),
    ("playback.start", "space id", "t lengthFrames session silent player editor observer viewId waitReady", "播放作品可指定 player。按视图试听须同时指定 editor、observer 和 viewId，不能带 player。t 为起点秒数。指定 lengthFrames 后按实际消费的帧数结束。silent 为真时照常计量，送出静音。"),
    ("playback.list", "", "", "查询播放会话、来源、时间、挂接情况和音频输出设备状态。监听失效后保留错误和计量到 playback.stop。"),
    ("playback.status", "session", "", "读取播放状态 phase、等待项 waitingFor、已消费帧数 consumedFrames、监听来源、启动计时、设备回调、欠载及切换记录。"),
    ("playback.seek", "session t", "", "把连续播放移动到内容时间 t 秒。定长试听保持原区间，重新选段须另起会话。"),
    ("playback.stop", "session", "", "立即停止并释放指定会话，返回最后的计量。已播完的定长试听保留 completed 结果。"),
    ("blank", "", "", "打开独立空白编辑空间。"),
    ("plugins", "", "space", "列出插件的完整声明。指定 space 时为该空间实际使用的版本，省略时为各插件最新的一版。"),
    ("library", "", "", "列出大文件夹里每个插件的全部版本、大小、使用它的环境，以及读不出来的包。"),
    ("uninstall", "plugin", "digest force", "卸载插件。digest 为摘要或其开头，只卸这一版，省略时卸下全部版本。被已关闭的环境引用时须指定 force。仍被打开的空间使用时请先关闭相应空间。"),
    ("editors", "space id", "slot", "列出目标合成可用的完整编辑器标识。给出 slot 时只返回适合该位置的编辑器，按首选和完整标识排序。"),
    ("rename", "space id title", "revision", "重命名合成。"),
    ("env.list", "", "", "列出磁盘环境和打开的空间。"),
    ("env.import", "path environment", "", "从目录导入独立环境，保留编号。"),
    ("env.save", "space environment", "", "把当前空间另存为新的本地环境。原空间保持不变。"),
    ("env.export", "path", "environment space includePackages", "向新目录导出整个环境，environment 和 space 任选一个。"),
    ("env.copy", "space from roots", "revision sourceRevision", "从另一已打开空间按引用闭包复制并重新编号。"),
    ("folder.set", "space name ids", "revision", "替换文件夹引用，空数组删除分组。"),
    ("asset.import", "space path", "title revision", "从绝对路径导入素材。"),
    ("asset.delete", "space id", "revision", "移除未被引用的素材。"),
    ("asset.export", "space id path", "", "将素材写到未占用的绝对路径。"),
    ("assets", "space", "", "列出环境中的素材。"),
    ("candidates", "space id path", "revision editor observer viewId action args", "查询逻辑、指定编辑器视图或动作草稿字段的可选值和显示名称。path 相对于表单，editor 与 action 互斥，args 仅用于动作。动作的 path 为空字符串时返回按当前 provider 展开后的 schema。"),
    ("catalog", "space id collection", "query revision", "读取投影公开的集合及其稳定键。"),
    ("view.create", "space observer viewId", VIEW_STATE, "创建内存视图并挂接。用 view.save 选择是否独立保存。"),
    ("view.entries", "space observer viewId", "", "列出当前现场名、各现场的目标和显式绑定。"),
    ("view.store", "space observer viewId entry", "", "以新名字复制并切到当前现场的副本。"),
    ("view.recall", "space observer viewId entry", "", "取回指定现场及其最后一次导航。"),
    ("view.bind", "space observer viewId entry", "via unbind", "为当前合成指定默认现场，via=true 只绑定当前引用路径。unbind=true 取消该项。"),
    ("view.forget", "space observer viewId entry", "", "删除未激活的现场及指向它的绑定。"),
    ("view.read", "space observer viewId", "entry path", "读取已挂接的视图文档及 token。给出路径只读局部。"),
    ("view.write", "space observer viewId token document", "entry preview", "按整份文档版本提交视图，可仅试算。"),
    ("view.patch", "space observer viewId token patches", "entry preview", "按文档路径修改视图，不编辑作品。"),
    ("view.batch", "space changes", "preview", "同时校验并提交多份已挂接视图，任何一项冲突则不修改。"),
    ("view.save", "space observer viewId name", "autosave template replace entries", "保存到本机 Views 下的具名文件。默认绑定自动保存，通用模板只保存副本。"),
    ("view.open", "space observer viewId name", "autosave id mapping", "把文件加载到新视图并挂接。默认独立副本，id 用于通用模板。"),
    ("view.saved", "", "name", "列出本机视图文件。给出 name 读取磁盘文档。"),
    ("view.flush", "", "", "等待视图文件和恢复记录写入，报告后台错误。"),
    ("view.remember", "space items", "profile", "为本环境记住指定的自动保存视图及其顺序，第一个为主视图。"),
    ("view.resume", "space", "profile", "按本机记录在新空间恢复视图和挂接，已存在的同名视图优先。"),
    ("view.attach", "space observer viewId", "", "让本连接使用已有视图。重复挂接只返回当前状态。"),
    ("view.detach", "space observer viewId", "", "离开视图，取消本连接的手势。可再次挂接。"),
    ("view.list", "space", "observer viewId", "查询具名视图、目标、位置、焦点、状态实例和本连接挂接状态。"),
    ("view.update", "space observer viewId", VIEW_STATE+" generation", "更新已挂接视图的指定字段，传 generation 可以拒绝覆盖较新的视图。"),
    ("view.close", "space observer viewId", "", "关闭已挂接且无人共用的视图。要保留视图请改用 view.detach。"),
    ("view", "space id", "editor settings observer viewId", "选择目标合成的编辑器或其设置。跨连接共享前用 view.attach。"),
    ("pointer", "space observation phase", "observer viewId x y pressure includeValues", "以编辑图的像素坐标操作，整笔沿用一个观察号。按下和拖动默认只回预览状态。"),
    ("job.start", "space id name args", "plugin request revision output", "在只读快照上启动后台动作。带 output 时直接交付文件，无须采纳。"),
    ("job.list", "space", "", "列出当前空间的后台任务。"),
    ("job.status", "space job", "", "读取进度及冲突状态。"),
    ("job.cancel", "space job", "", "请求取消后台任务。"),
    ("job.discard", "space job", "", "撤回本次需求并移除任务记录，保留已导出的文件。"),
    ("job.observe", "space job", "request player", "预览后台结果。"),
    ("job.commit", "space job", "", "检查读取前提并原子采纳结果。"),
    ("install", "path", "", "从本地绝对路径安装插件，可以是 .cti 文件，或带 package.json 的包文件夹。不同版本并存。"),
    ("env.create", "environment", "", "新建空环境。"),
    ("open", "environment", "", "打开环境，返回空间标识 space。"),
    ("create", "space plugin", "title values revision autoConnect current rebind", "创建合成。传 autoConnect=true 使用创建方案，可传 current 指定来源。复制并改指一处时，传 revision 和 rebind，省略 values、autoConnect、current。"),
    ("state", "space", "observer viewId", "读取空间状态和修订号。"),
    ("read", "space id", "path revision references metadataOnly", "按路径读取合成逻辑。metadataOnly=true 时省去逻辑值，仅返回合成描述。返回的 stablePath 和 revision 可用于 patch。references=true 另列本合成和它直接引用的来源被哪些位置使用。"),
    ("observe", "space id", "request revision observer viewId editor player preview stats delivery appearance demand demandTarget targetQuery valueRange", "取投影或编辑图。request 决定运算，delivery 决定图像交付。裁框内目标默认给前 64 项，用 frame.targets 续读。若发布了 plot，沿用原图绘图区。值投影可用 valueRange 分段读取。"),
    ("value.read", "space result", "valueRange", "取同一结果指定范围的 JSON 文字，沿用原修订和请求，不重新求值。"),
    ("value.release", "space result", "", "归还分段观察的结果编号，不改作品。"),
    ("frame.get", "space frame", "delivery targetQuery", "从原图重新交付，不重算。裁框相对原图，返回与新裁框相交的目标。若发布了 plot，沿用原图绘图区。"),
    ("frame.targets", "space frame", "targetQuery", "按已保存的裁框查询目标，不新建帧、不取像素。按发布顺序分页，坐标仍在原图上。若发布了 plot，沿用原图绘图区。"),
    ("frame.point", "space frame x y", "targetQuery", "将交付图坐标映回原图，只列包含返回坐标的候选。交互还需所属编辑视图的有效 observation。若发布了 plot，沿用原图绘图区。"),
    ("frame.stats", "space", "", "检查会话帧保留池和进程共享图的实际分配与复用计数。"),
    ("frame.list", "space", "", "列出本空间仍保留的帧，desktop 标记来自桌面的帧。"),
    ("frame.release", "space frame", "", "归还一个帧号。不改作品。"),
    ("frame.watch", "space enabled", "", "为这个空间开启或停止保留桌面实际显示的观察图。"),
    ("frame.show", "space", "frame observer viewId", "让已打开的桌面只读展示一帧，省略 frame 恢复原画面。"),
    ("preview", "space id patches", "request revision target compare stats includeBefore", "试算应用补丁后本合成或下游的投影。可对照指定取样的前后结果，不产生作品修订。"),
    ("capabilities", "space id", "revision", "查询此投影可用的处理工具、插入位置、播放器和编辑器。"),
    ("impact", "space id", "revision path", "沿引用反查可能受影响的下游及路径。指定取样的实际变化用 preview 核对。"),
    ("transaction", "space revision steps", "preview target request stats includeBefore", "在同一草稿中创建、复制、修改和改指。可先预演，正式提交只产生一次撤销。"),
    ("patch", "space id patches", "revision", "按顺序应用 JSON Patch。add 和 replace 需传 value。"),
    ("write", "space id values", "revision", "提交完整的合成逻辑。"),
    ("action", "space id name args", "plugin request revision", "调用插件动作，名称和参数可用 discover 查询。"),
    ("undo", "space", "revision", "撤销上一次编辑。"),
    ("redo", "space", "revision", "重做上一次撤销的编辑。"),
    ("delete", "space id", "revision", "删除合成。"),
    ("discover", "plugin", "space", "查询插件的公开声明。"),
    ("batch", "space edits", "revision", "一次提交多份编辑，每项传 id 和 values 或 patches。"),
    ("close", "space", "", "关闭空间。"),
]

# Reproducible examples. The GUI route uses a pair of refs named /source.
SEEK_SECONDS = 8.5
SEEK = ["id:transport/seek", f"type:{SEEK_SECONDS}", "key:enter"]
DESCEND = ["id:tab/inspector", "id:source/source"]
ROUND_TRIP = DESCEND * 2 + SEEK + ["id:stage/syncBack"] * 2
SHIFT = [dict(position=dict(t=12)), dict(position=dict(t=10), reverse=True)]


def tools():
    catalog = []
    for name, required, optional, description in SIGNATURES:
        fields = {k: FIELDS[k] for k in (required + " " + optional).split()}
        if name.startswith("view."):
            fields = {k: VIEW_FIELDS.get(k, v) for k, v in fields.items()}
        if name in ("observe", "frame.get"):
            fields["targetQuery"] = TARGET_FIRST
        if name == "runtime.resources":
            fields["instances"] = dict(oneOf=[FIELDS["instances"], INSTANCE_PAGE],
                                       description="省略只返回全局摘要。传 all 取全部明细，传对象取一页匹配的实例。")
        if name in REQUESTS:
            fields["request"] = REQUESTS[name]
        schema = record(fields, required.split())
        if name == "playback.start":
            fields.update(MONITOR_FIELDS)
            schema["allOf"] = [{
                "if": {"anyOf": [{"required": [key]} for key in MONITOR_FIELDS]},
                "then": {"required": list(MONITOR_FIELDS), "not": {"required": ["player"]}},
            }]
        if name == "create":
            schema["allOf"] = [{"anyOf": [{"not": {"required": ["rebind"]}},
                {"required": ["revision"], "not": {"anyOf": [{"required": [k]} for k in ("values", "autoConnect", "current")]}}]}]
        if name == "observe":
            schema["allOf"] = [{
                "if": {"required": ["valueRange"]},
                "then": {"not": {"anyOf": [{"required": [k]} for k in ("delivery", "targetQuery", "editor", "preview")]}},
            }, {
                "if": {"required": ["demandTarget"]},
                "then": {"required": ["demand"], "properties": {"demand": {"const": "latest"}}},
            }, {
                "if": {"required": ["demand"], "properties": {"demand": {"const": "latest"}}},
                "then": {"required": ["observer", "viewId"],
                         "properties": {k: {"minLength": 1} for k in ("observer", "viewId")}},
            }]
        catalog.append(dict(name=name, description=description, inputSchema=schema))
    return catalog


def reference_source():
    return ("//! Generated by sdk/protocol.py.\n"
            + "pub const fields = [_][]const u8{ " + ", ".join(map(compact, REF_FIELDS)) + " };\n"
            + "pub const locators = [_][]const u8{ " + ", ".join(map(compact, REF_LOCATE["enum"])) + " };\n")


def zig_source():
    rows = tools()
    view_fields = [(row["name"].replace(".", "_") + "_fields", row["inputSchema"]["properties"])
                   for row in rows if row["name"] in ("view.create", "view.update")]
    lines = ["//! Generated by sdk/protocol.py. Edit the SDK declaration and regenerate."]
    for name, fields in (("location_request_fields", LOCATION["properties"]),
                         ("location_position_fields", POSITION["properties"]),
                         ("member_fields", MEMBER["properties"]),
                         ("back_fields", [key for key in BACK["properties"] if key not in BACK_OPTIONS]),
                         ("sync_fields", BACK["properties"]),
                         ("target_query_fields", TARGET_QUERY["properties"]),
                         ("instance_query_fields", INSTANCE_PAGE["properties"]),
                         ("target_columns", TARGET_FIELDS),
                         *view_fields,
                         ("tool_names", [row["name"] for row in rows])):
        lines.append("pub const " + name + " = [_][]const u8{ " + ", ".join(map(compact, fields)) + " };")
    for name, field in LOCATION["properties"].items():
        if "default" in field:
            lines.append(f"pub const location_{name} = {compact(field['default'])};")
    for key, field in TARGET_QUERY["properties"].items():
        for bound in ("default", "maximum"):
            if bound in field:
                lines.append(f"pub const target_{key}_{bound} = {compact(field[bound])};")
    for key, field in INSTANCE_PAGE["properties"].items():
        for bound in ("default", "minimum", "maximum"):
            if bound in field:
                lines.append(f"pub const instance_{key}_{bound} = {compact(field[bound])};")
    lines.append("pub const tools_json = [_][]const u8{")
    for row in rows:
        lines.extend(["    " + chr(92)*2 + compact(row), "    ,"])
    return "\n".join(lines + ["};", ""])


def field_table(form):
    yield "| 字段 | 类型 | 约束 | 默认值 | 用途 |"
    yield "| --- | --- | --- | --- | --- |"
    for k, v in form["properties"].items():
        limits = [f"{op} {v[key]}" for key, op in (("minimum", "≥"), ("maximum", "≤")) if key in v]
        if "enum" in v:
            limits.append("、".join(v["enum"]))
        if "pattern" in v:
            limits.append(f"`{v['pattern']}`")
        if k in form["required"]:
            limits.append("必填")
        default = compact(v["default"]) if "default" in v else "—"
        yield f"| `{k}` | {v['type']} | {'，'.join(limits) or '—'} | {default} | {v['description']} |"


def manual():
    yield "# MCP 操作与引用定位字段"
    yield ""
    yield "本页由 [protocol.py](../protocol.py) 生成。在 SDK 根目录运行 `python3 -B protocol.py 工具名` 查看完整的输入 Schema。"
    yield "不指定工具名时输出整个工具清单。连接宿主后用 `Client.tools()` 查询同一份声明。"
    yield "操作另一入口的已有视图前，先用 [view.list 和 view.attach](Views.md) 获取当前目标与视图状态。"
    yield "查看或回收本进程闲置资源时，参阅[运行时资源](Runtime.md#运行时资源)。"
    yield ""
    yield "## runtime.resources 的 instances"
    yield ""
    yield '省略时返回全局摘要。传 `"all"` 附上全部行。传对象按下表筛选、续页，见[计量示例](Metering.md)。'
    yield ""
    yield from field_table(INSTANCE_PAGE)
    yield ""
    yield "## 观察和复看的 targetQuery"
    yield ""
    yield from field_table(TARGET_QUERY)
    yield ""
    yield "坐标、裁框和续读见[图内目标](Frames.md#按需查图内目标)。"
    yield ""
    yield "## playback.start 的试听来源"
    yield ""
    yield "按[视图试听](Runtime.md#按视图试听)时，下列三个字段必须同时传入，不能传 player。播放作品时省略三项，按需指定 [player](Runtime.md#选择播放器)。"
    yield ""
    yield from field_table(record(MONITOR_FIELDS))
    yield ""
    yield "连续播放和[定长试听](Monitoring.md#定长试听)共用上述来源。按 48 kHz 计，lengthFrames=14400 表示听满 0.3 秒内容。"
    yield ""
    yield "## locate 的 request"
    yield ""
    yield from field_table(LOCATION)
    yield ""
    yield "position 的字段由映射插件解释。path 在工具最外层提供，宿主调用 ct_locate 时把它加入 request。"
    yield ""
    yield "## positions 中的每一项"
    yield ""
    yield from field_table(POSITION)
    yield ""
    yield "## member"
    yield ""
    yield from field_table(MEMBER)
    yield ""
    yield '例如 `{"collection":"tracks","key":"vocal"}`。此格式用于定位，合成逻辑里 member 字段的集合已由 Schema 指定，仍存键字符串。详见[引用定位](Location.md)。'
    yield ""
    yield "## 工具清单"
    yield ""
    yield "| 工具 | 必填参数 | 可选参数 | 用途 |"
    yield "| --- | --- | --- | --- |"
    for name, required, optional, description in SIGNATURES:
        yield f"| `{name}` | {required or '—'} | {optional or '—'} | {description} |"


def documents(base):
    yield base / "Tools.md", "\n".join(manual()) + "\n"
    page = base / "Spec.md"
    spec = page.read_text(encoding="utf-8")
    ref = next(line for line in spec.splitlines() if line.startswith("| ref |"))
    modes = "、".join(REF_LOCATE["enum"])
    desc = REF_LOCATE["description"]
    yield page, spec.replace(ref, f"| ref | 必填 format（单名或格式数组），可填 required 和 [locate](Location.md)（{modes}）。{desc} custom 定位读取的逻辑由宿主追踪。 | 0 表示未连接 |")
    page = base / "Automation.md"
    auto, start_marker, rest = page.read_text(encoding="utf-8").partition("<!-- generated navigation -->")
    _, end_marker, tail = rest.partition("<!-- end navigation -->")
    if not start_marker or not end_marker:
        raise ValueError("Automation.md 缺少导航示例区段")
    yield page, auto.rstrip() + f"""

<!-- generated navigation -->
### 连续进入两层并移动游标

跳到 {SEEK_SECONDS} 秒的完整步骤为 `{';'.join(SEEK)}`。选中来源后桌面可能切回舞台，下一次进入前用 `{DESCEND[0]}` 重新打开检查器。

假设当前合成和下一层都用 `/source` 直接引用唯一来源，两步均无歧义。下列参数演示从最内层移动游标，再按映射连续返回两层。若脚本还需先选中 3 号合成，就在双引号内最前面加 `id:composition/3;`。

```sh
--nanoui-script="{';'.join(ROUND_TRIP)}"
```

查看当前控件用 `targets:绝对路径`。对于带列表的逻辑，先展开相关行，再按实际稳定路径替换 `{DESCEND[1]}`。命中多个分支时先在歧义面板选定一个。
<!-- end navigation -->""" + (tail or "\n")
    page = base / "Mock.md"
    start, _, rest = page.read_text(encoding="utf-8").partition("仍在 SDK 根目录运行下列两条命令。")
    _, _, end = rest.partition("第一条的 `result`")
    if not end:
        raise ValueError("Mock.md 缺少定位示例区段")
    commands = "\n".join("python3 -B mock.py ../shift --locate /source --values '" +
                         compact(dict(source=8)) + "' --request '" + compact(query) + "'" for query in SHIFT)
    yield page, start + f"""仍在 SDK 根目录运行下列两条命令。

```sh
{commands}
```

第一条的 `result`""" + end


def outputs(base, zig):
    """Generate the shared interface entirely from the independent author kit."""
    yield from documents(base / "docs")
    validator = base / "validator"
    reference = validator / "reference.zig"
    yield reference, reference_source()
    if zig is None:
        return
    yield zig, zig_source()
    # The host builds offline, with no access to the SDK at build or run time.
    # Use the newly generated reference even if the old SDK copy is stale.
    target = zig.parent / "validator"
    yield target / reference.name, reference_source()
    for source in sorted(validator.glob("*.zig")):
        if source != reference:
            yield target / source.name, source.read_text(encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="查询 Cutrans SDK 工具定义或检查生成内容。")
    parser.add_argument("name", nargs="?", choices=[name for name, *_ in SIGNATURES])
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--generate", action="store_true")
    parser.add_argument("--zig", type=Path, help="同时核对或写入宿主协议文件及其同级 validator 目录。")
    args = parser.parse_args()
    if not args.generate and not args.check:
        if args.zig:
            parser.error("--zig 需要 --check 或 --generate")
        rows = tools()
        print(json.dumps(next(t for t in rows if t["name"] == args.name) if args.name else rows,
                         indent=2, ensure_ascii=False))
        return
    base = Path(__file__).resolve().parent
    expected = dict(outputs(base, args.zig))
    if args.zig:
        extra = set((args.zig.parent / "validator").glob("*.zig")) - expected.keys()
        if extra:
            raise SystemExit(f"宿主检查器含 SDK 未声明的文件，请核对 {sorted(extra)[0]}")
    for path, data in expected.items():
        content = data.encode("utf-8")
        if path.is_file() and path.read_bytes() == content:
            continue
        if args.check:
            raise SystemExit(f"生成内容与公开协议不一致，请重新生成 {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


if __name__ == "__main__":
    main()
