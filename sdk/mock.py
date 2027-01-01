#!/usr/bin/env python3
"""Run the SDK's ABI 49 bitcode in a temporary process, without Cutrans."""
import argparse
import base64
import copy
import ctypes as C
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import uuid

if __package__:
    from . import pack, protocol
else:
    import pack
    import protocol

P, S, I, D, Z, U = C.c_void_p, C.c_char_p, C.c_int, C.c_double, C.c_size_t, C.c_uint64
# Keep the public callback order and signatures visible. Use void* for returned
# char* too, so ctypes cannot copy or implicitly release a borrowed string.
F = C.CFUNCTYPE
CALLS = [
    ("kind", F(I,P)), ("get", F(P,P,S)), ("at", F(P,P,Z)), ("count", F(Z,P)),
    ("number", F(D,P)), ("text", F(P,P)), ("data", F(P,P,C.POINTER(Z))),
    ("num", F(P,P,D)), ("boolean", F(P,P,I)), ("str", F(P,P,S)),
    ("object", F(P,P)), ("array", F(P,P)), ("clone", F(P,P,P)),
    ("put", F(None,P,P,S,P)), ("append", F(None,P,P,P)), ("set", F(None,P,P,Z,P)),
    ("buffer", F(P,P,Z,C.POINTER(P))), ("read", F(P,P,U,P)), ("asset", F(P,P,U)),
    ("store", F(U,P,S,P)), ("symbol", F(P,P,S,S,C.POINTER(P))), ("fail", F(P,P,S)),
    ("progress", F(I,P,D,S)), ("resource", F(P,P,S,P,Z,P,P)), ("handle", F(P,P,P,S)),
    ("key", F(P,P,Z)), ("preview", F(P,P)),
    ("format", F(P,P,U)), ("catalog", F(P,P,U,S)),
]
EDITOR_CALLS = [
    ("selectKeys", F(P,P,S,P)), ("catalogQuery", F(P,P,U,S,P)),
    ("file", F(P,P,S,S)), ("byKey", F(P,P,S)), ("setByKey", F(None,P,P,S,P)),
    ("pending", F(P,P,P,P,P,P)), ("deviceHandle", F(P,P,P,S)),
    ("ephemeral", F(None,P)), ("cacheAvailable", F(Z,P)),
    ("restore", F(P,P,S,U,C.POINTER(U))), ("checkpoint", F(I,P,S,U,P)),
    ("appearance", F(P,P)),
]
INSTANCE_CALLS = [
    ("acquireInstance", F(P,P,S,S,P,Z,C.c_uint32,Z,P,P,P,P,C.POINTER(P),C.POINTER(C.c_uint32))),
    ("releaseInstance", F(None,P,P)),
    ("assetDigest", F(P,P,U)), ("fileDigest", F(P,P,S,S)), ("cancelled", F(I,P)),
]
OUTPUT_CALLS = [
    ("outputWrite", F(I,P,S,U,P,Z)), ("outputReset", F(I,P)),
]
BOUND_CALLS = [("linked", F(P,P,S))]
OK, BUDGET, CANCELLED, FAILED, INVALID, UNAVAILABLE = range(6)


Alloc, Free, External = F(P,P,Z,Z), F(None,P,P), F(P,P,Z,C.c_uint32)
Retain, Release = F(P,P,P), F(None,P)
ReportPool = F(None,P,U,U,U,C.c_uint32)


class CTStorage(C.Structure):
    _fields_ = [("context", P), ("release", Release)]


class CTMemory(C.Structure):
    _fields_ = [("context", P), ("alloc", Alloc), ("free", Free), ("external", External),
                ("retain", Retain), ("reportPool", ReportPool)]


MemoryPtr = C.POINTER(CTMemory)
Create, Destroy = F(P,P,MemoryPtr), F(None,P,MemoryPtr)


class CT(C.Structure):
    _fields_ = [("abi", C.c_uint32), ("user", P), ("request", P), ("state", P),
                *CALLS, ("editor", S), *EDITOR_CALLS, ("accessHint", C.c_uint32), *INSTANCE_CALLS,
                ("memory", MemoryPtr), *OUTPUT_CALLS, *BOUND_CALLS]


class Completion(C.Structure):
    _fields_ = [("token", P), ("cancelled", F(I,P)), ("finish", F(None,P,S))]


def complete(job, start, join, cancel):
    # ctypes releases the GIL during native calls. Keep the ticket callbacks
    # alive until the author's join returns, including for asynchronous finish.
    ready = threading.Event()
    messages = []
    token = id(ready)

    @F(I,P)
    def cancelled(key):
        return int(cancel or key != token)

    @F(None,P,S)
    def finish(key, message):
        messages.append(message if key == token else b"invalid completion ticket")
        ready.set()

    ticket = Completion(token, cancelled, finish)
    F(None,P,Completion)(start)(job, ticket)
    ready.wait()
    F(None,P)(join)(job)
    ensure(len(messages) == 1, "DuplicateCompletion · pending 必须恰好完成一次")
    if cancel:
        detail = messages[0].decode(errors="replace") if messages[0] else ""
        raise ValueError("Cancelled · pending" + (" · " + detail if detail else ""))
    if messages[0] is not None:
        raise ValueError("pending · " + messages[0].decode())


class Resource:
    def __init__(self, name, handle, cost, release, wait):
        self.name, self.handle, self.cost = name, handle, cost
        self.release, self.wait = release, wait


class Block:
    """One physical allocation or external ticket, possibly with several holders."""
    def __init__(self, field, size, storage):
        self.field, self.size, self.storage = field, size, storage
        self.holders = 0
        self.detached = False


class Memory:
    """A separate CTMemory and token table per call or retained instance."""
    EXTERNAL = ("knownBytes", "estimatedBytes", "unknownCount")

    def __init__(self, pool, retained=False):
        self.pool, self.retained = pool, retained
        self.blocks = {}
        self.size = 0
        self.snapshot = None
        self.budget_denied = False
        self.api = C.pointer(CTMemory(id(self), Alloc(self.alloc), Free(self.free),
                                      External(self.external), Retain(self.retain), ReportPool(self.report_pool)))

    def report_pool(self, memory, active, idle, reclaimable, delay):
        if (not self.retained or memory != C.addressof(self.api.contents) or reclaimable > idle
                or max(active, idle) > sys.maxsize):
            return
        with self.pool.lock:
            self.snapshot = dict(activeBytes=active, idleBytes=idle, reclaimableBytes=reclaimable,
                                 idleDelayMs=delay, reports=1 + (self.snapshot or {}).get("reports", 0))

    def alloc(self, context, size, alignment):
        if (context != id(self) or not size or not 1 <= alignment <= 1 << 20
                or alignment & (alignment - 1)):
            return None
        return self.create("managedBytes", size, alignment)

    def external(self, context, size, kind):
        if context != id(self) or kind >= len(self.EXTERNAL) or (size == 0) != (kind == 2):
            return None
        return self.create(self.EXTERNAL[kind], size, 0)

    def create(self, field, size, alignment):
        # The ticket holds no copy of the external data. For managed buffers
        # charge the user's payload once, independently of alignment padding.
        if size > sys.maxsize:
            return None
        if self.retained and not self.pool.reserve(size):
            self.budget_denied = True
            return None
        try:
            if alignment:
                storage = C.create_string_buffer(size + alignment - 1)
                token = (C.addressof(storage) + alignment - 1) & -alignment
            else:
                storage = object()
                token = id(storage)
            block = Block(field, size, storage)
            with self.pool.lock:
                # The host reports byte counters as signed 64-bit integers.
                if self.pool.memory["current"]["bytes"] + size > sys.maxsize:
                    raise OverflowError
                self.blocks[token] = block
                self.size += size
                self.pool.record(block, 1)
                if self.retained:
                    self.pool.change("retainedBytes", size)
            return token
        except (MemoryError, OverflowError):
            with self.pool.lock:
                if self.retained:
                    self.pool.reserved -= size
                    self.pool.stats["allocationDenied"] = self.pool.stats.get("allocationDenied", 0) + 1
                self.pool.memory["denied"] += 1
            return None

    def retain(self, context, token):
        if context != id(self):
            return None
        with self.pool.lock:
            block = self.blocks.get(token)
            if block is None:
                return None
            try:
                handle = CTStorage(None, self.pool.release_storage)
                address = C.addressof(handle)
                handle.context = address
                self.pool.holds[address] = (handle, block)
                block.holders += 1
                return address
            except MemoryError:
                return None

    def free(self, context, token):
        if context != id(self):
            return
        with self.pool.lock:
            block = self.blocks.pop(token, None)
            if block is None:
                return
            self.size -= block.size
            if self.retained:
                self.pool.reserved -= block.size
                self.pool.change("retainedBytes", -block.size)
            if block.holders:
                block.detached = True
                self.pool.change("detachedBytes", block.size)
                self.pool.change("detachedCount", 1)
            else:
                self.pool.record(block, -1)

    def close(self):
        # Also covers partial constructions and calls returning an error.
        while self.blocks:
            self.free(id(self), next(iter(self.blocks)))
        self.api = None


class Instance:
    def __init__(self, identity, memory, obj, destroy, shrink):
        self.identity, self.memory = identity, memory
        self.obj, self.destroy, self.shrink, self.leases = obj, destroy, shrink, 1


class Instances:
    """One fixed set of packages per mock process. No concurrent constructors."""
    DEFAULT_BUDGET = 128 << 20
    COUNT_LIMIT = 1024

    def __init__(self, budget=DEFAULT_BUDGET):
        self.entries = []
        self.budget, self.reserved, self.serial = budget, 0, 0
        self.lock = threading.Lock()
        self.local = threading.local()
        self.holds = {}
        self.release_storage = Release(self.release_held)
        self.stats = dict(creates=0, hits=0, destroys=0)
        current = dict(managedBytes=0, knownBytes=0, estimatedBytes=0, unknownCount=0,
                       bytes=0, retainedBytes=0, detachedBytes=0, detachedCount=0)
        self.memory = dict(budgetBytes=budget, current=current, peak=current.copy(),
                           allocations=0, releases=0, denied=0)

    def change(self, key, delta):
        current, peak = self.memory["current"], self.memory["peak"]
        current[key] += delta
        peak[key] = max(peak[key], current[key])

    def record(self, block, sign):
        # An unknown ticket counts as one, never one byte.
        self.change(block.field, sign * (block.size or 1))
        self.change("bytes", sign * block.size)
        self.memory["allocations" if sign == 1 else "releases"] += 1

    def release_held(self, context):
        with self.lock:
            item = self.holds.pop(context, None)
            if item is None:
                return
            _, block = item
            block.holders -= 1
            if not block.holders and block.detached:
                self.change("detachedBytes", -block.size)
                self.change("detachedCount", -1)
                self.record(block, -1)

    def callback(self, function, arg, memory):
        previous = getattr(self.local, "in_callback", False)
        self.local.in_callback = True
        try:
            return function(arg, memory.api)
        finally:
            self.local.in_callback = previous

    def drop(self, item):
        # Already removed under the lock. A destructor may join a worker
        # which uses the same CTMemory, so never call it under that lock.
        try:
            self.callback(Destroy(item.destroy), item.obj, item.memory)
        finally:
            item.memory.close()
            with self.lock:
                self.stats["destroys"] += 1

    def shrink_idle(self):
        # The mock executes requests serially. Protect the victim from eviction
        # during its callback without holding a lock over plugin code.
        count = 0
        for item in self.entries.copy():
            with self.lock:
                if item not in self.entries or item.leases or not item.shrink:
                    continue
                item.leases += 1
            try:
                self.callback(Destroy(item.shrink), item.obj, item.memory)
                count += 1
            finally:
                self.release(item)
        return count

    def close(self):
        while self.entries:
            self.drop(self.entries.pop())

    def release(self, item):
        with self.lock:
            item.leases -= 1
            if not item.leases:
                # The first idle entry is the least recently returned.
                self.entries.remove(item)
                self.entries.append(item)

    def reserve(self, size, *, opening=False):
        # Reserve actual new bytes before allocating, including on worker
        # threads. An impossible request must leave unrelated idle entries intact.
        while True:
            with self.lock:
                needed = self.reserved + size - self.budget
                if needed <= 0 and (not opening or len(self.entries) < self.COUNT_LIMIT):
                    self.reserved += size
                    return True
                idle = [i for i in self.entries if not i.leases and (needed <= 0 or i.memory.size)]
                if not idle or sum(i.memory.size for i in idle) < needed:
                    self.memory["denied"] += 1
                    if not opening:
                        self.stats["allocationDenied"] = self.stats.get("allocationDenied", 0) + 1
                    return False
                victim = idle[0]
                self.entries.remove(victim)
            self.drop(victim)

    def borrow(self, identity, hint, arg, create, destroy, shrink):
        if getattr(self.local, "in_callback", False):
            return None, INVALID
        with self.lock:
            for item in self.entries:
                if item.identity == identity and (identity[-1] == 0 or not item.leases):
                    item.leases += 1
                    self.stats["hits"] += 1
                    return item, OK
            if not self.budget or hint > self.budget:
                self.memory["denied"] += 1
                return None, BUDGET
        if not self.reserve(0, opening=True):
            return None, UNAVAILABLE
        memory = Memory(self, retained=True)
        obj = self.callback(Create(create), arg, memory)
        if not obj:
            memory.close()
            with self.lock:
                self.stats["failures"] = self.stats.get("failures", 0) + 1
            return None, BUDGET if memory.budget_denied else FAILED
        item = Instance(identity, memory, obj, destroy, shrink)
        with self.lock:
            self.entries.append(item)
            self.stats["creates"] += 1
        return item, OK


def summary(value):
    if isinstance(value, Resource):
        return {"resource": value.name, "cost": value.cost}
    if isinstance(value, (bytes, bytearray)):
        return {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    raise ValueError("输出含未知类型")


def ensure(test, reason):
    if not test:
        raise ValueError(reason)


def fixture(text):
    def from_file(obj):
        if set(obj) == {"$file"}:
            return Path(obj["$file"]).read_bytes()
        return obj
    return json.loads(text, object_hook=from_file)


KEY = re.compile(protocol.MEMBER["properties"]["key"]["pattern"])
FIELD = re.compile(protocol.MEMBER["properties"]["collection"]["pattern"])
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,179}")
SCALARS = {"string", "integer", "number", "boolean"}


def check_catalog(rows, path, collection=None):
    fields = collection.get("fields", {}) if collection else {}
    expected = {"$id", "name", *fields}
    if collection and collection.get("hierarchy"):
        expected.add("parent")
    parents = {}
    for i, row in enumerate(rows):
        here = f"{path}/{i}"
        ensure(isinstance(row, dict) and isinstance(row.get("name"), str)
               and isinstance(row.get("$id"), str) and KEY.fullmatch(row["$id"]), f"{here} 需要 $id 和 name")
        key = row["$id"]
        ensure(key not in parents, f"{here} 重复的键 {key}")
        if collection is not None:
            ensure(set(row) == expected, f"{here} 与公开目录的字段不符")
        parent = row.get("parent", "")
        ensure(isinstance(parent, str) and (not parent or KEY.fullmatch(parent)), f"{here}/parent 无效")
        parents[key] = parent
        for name, value in row.items():
            if name in ("$id", "name", "parent"):
                continue
            ensure(FIELD.fullmatch(name) and type(value) in (bool, str, int, float)
                   and (not isinstance(value, float) or math.isfinite(value)), f"{here}/{name} 需要标量")
            if name in fields:
                ensure(fields[name]["type"] in SCALARS, f"{here}/{name} 需要标量")
                normalize_fields(fields[name], value, f"{here}/{name}", None)
    # Resolve forward links too. A finished chain need not be walked again.
    done = set()
    for start in parents:
        chain, key = set(), start
        while key and key not in done:
            ensure(key in parents, f"{path} 指向不存在的 parent {key}")
            ensure(key not in chain, f"{path} 的 parent 形成循环 {key}")
            chain.add(key)
            key = parents[key]
        done.update(chain)
    return set(parents)


def query_rows(rows, query, *, catalog=False):
    allowed = {"keys", "parent", "field", "from", "until"}
    if not catalog:
        allowed.add("parentField")
    ensure(isinstance(query, dict) and query.keys() <= allowed, "query 需要对象，请检查筛选字段")
    keys = query.get("keys", [])
    ensure(isinstance(keys, list) and all(isinstance(k, str) and KEY.fullmatch(k) for k in keys),
           "query/keys 需要键数组")
    wanted = set(keys)
    if "parent" in query:
        parent = query["parent"]
        ensure(isinstance(parent, str) and (not parent or KEY.fullmatch(parent)), "query/parent 需要键或空串")
    ensure("parentField" not in query or "parent" in query, "query/parentField 需要指定 parent")
    for name in ("parentField", "field"):
        if name in query:
            ensure(isinstance(query[name], str) and FIELD.fullmatch(query[name]), f"query/{name} 需要字段名")
    for name in ("from", "until"):
        if name in query:
            ensure("field" in query, f"query/{name} 需要指定 field")
            ensure(type(query[name]) in (int, float) and math.isfinite(query[name]), f"query/{name} 需要有限数值")
    parent_field = query.get("parentField", "parent")
    begin, end = query.get("from", -math.inf), query.get("until", math.inf)
    ensure(begin <= end, "query/from 不能大于 until")
    result = []
    for row in rows:
        if wanted and row["$id"] not in wanted:
            continue
        if "parent" in query:
            ensure(isinstance(row.get(parent_field), str), f"筛选字段 {parent_field} 需要字符串")
            if row[parent_field] != parent:
                continue
        if "field" in query:
            value = row.get(query["field"])
            ensure(type(value) in (int, float) and math.isfinite(value), f"筛选字段 {query['field']} 需要数值")
            if not begin <= value < end:
                continue
        result.append(row)
    return result


class Sources:
    """Keep fixed upstream metadata separate from references in the current draft."""
    def __init__(self, args, spec, formats):
        self.schema, self.formats = spec.get("schema"), formats
        self.ref, self.asset = set(), set()
        self.resources, self.offers = set(), {}
        self.names, self.catalogs = {}, {}
        self.member_keys = {}
        for i, name in args.format:
            ensure(0 < i < 2**53 and i not in self.names and NAME.fullmatch(name), f"--format {i} 重复或无效")
            self.names[i] = name
        self.explicit = set(self.names)
        for i, text in args.catalog:
            data = json.loads(text)
            ensure(0 < i < 2**53 and i not in self.catalogs and isinstance(data, dict), f"--catalog {i} 重复或无效")
            for key, rows in data.items():
                path = f"--catalog {i}/{key}"
                ensure(FIELD.fullmatch(key) and isinstance(rows, list), f"{path} 需要集合名和目录数组")
                self.member_keys[i, key] = check_catalog(rows, path)
            self.catalogs[i] = data

    def bind(self, i, allowed, path):
        if isinstance(allowed, str):
            allowed = [allowed]
        ensure(isinstance(allowed, list) and allowed and
               all(isinstance(n, str) and NAME.fullmatch(n) for n in allowed) and len(set(allowed)) == len(allowed),
               f"{path} 的 format 需要单个格式名或无重复的非空格式名数组")
        if not i:
            return
        ensure(len(allowed) == 1 or i in self.explicit, f"{path} 请提供 --format {i}=格式名")
        name = self.names.setdefault(i, allowed[0])
        ensure(name in allowed, f"{path} 不接受合成 {i} 的格式 {name}")
        if i not in self.ref and name in self.formats:
            collections = self.formats[name].get("collections", {})
            for key, rows in self.catalogs.get(i, {}).items():
                if key in collections:
                    check_catalog(rows, f"--catalog {i}/{key}", collections[key])
        self.ref.add(i)

    def allows(self, name, key):
        return name not in self.formats or key in self.formats[name].get("collections", {})

    def catalog(self, i, key):
        name = self.names[i]
        ensure(self.allows(name, key), f"格式 {name} 没有集合 {key}")
        data = self.catalogs.get(i, {})
        ensure(key in data, f"请提供 --catalog {i}=JSON，包含集合 {key}")
        return data[key]

    def contains(self, i, key, member):
        if not i or not self.allows(self.names[i], key):
            return False
        self.catalog(i, key)
        return member in self.member_keys[i, key]


def published(spec, formats, values, refs):
    mapping = spec.get("publish", {})
    fmt = spec["projection"]
    if fmt in formats:
        ensure(set(mapping) == set(formats[fmt].get("collections", {})), f"publish 需要与 {fmt} 的 collections 一致")
    result = {}
    for key, descriptor in mapping.items():
        where = f"publish/{key}"
        # preflight checks the path, the required ref and the format. The
        # fixture supplies the complete public catalog of the direct source.
        if "source" in descriptor:
            result[key] = refs.catalog(values[descriptor["source"][1:]], key)
            continue
        ensure(isinstance(descriptor, dict) and descriptor.keys() <= {"path", "parent", "fields"}
               and isinstance(descriptor.get("path"), str), f"{where} 需要带 path 的对象")
        path = descriptor["path"]
        field = spec["schema"]["fields"].get(path[1:], {})
        ensure(FIELD.fullmatch(key) and path.startswith("/") and field.get("type") == "array" and field.get("identity"),
               f"{where} 需要指向顶层 identity 数组")
        schema = field["items"]["fields"]
        collection = formats.get(fmt, {}).get("collections", {}).get(key)
        fields = descriptor.get("fields", {})
        ensure(isinstance(fields, dict), f"{where}/fields 需要字段映射")
        if collection is not None:
            ensure(("parent" in descriptor) == collection.get("hierarchy", False), f"{where}/parent 与 hierarchy 不符")
            ensure(set(fields) == set(collection.get("fields", {})), f"{where}/fields 与公开字段不符")
        for name, source in fields.items():
            kind = schema.get(source, {}).get("type") if isinstance(source, str) else None
            ensure(FIELD.fullmatch(name) and name not in ("name", "parent") and kind in SCALARS,
                   f"{where}/fields/{name} 需要行内标量")
            if collection is not None:
                ensure(kind == collection["fields"][name]["type"], f"{where}/fields/{name} 类型不符")
        exposed = {"$id": "$id", "name": field.get("label", "$id"), **fields}
        if "parent" in descriptor:
            parent = descriptor["parent"]
            relation = schema.get(parent, {}) if isinstance(parent, str) else {}
            ensure(relation.get("type") == "local" and relation.get("target") == path,
                   f"{where}/parent 需要指向同一数组的 local 字段")
            exposed["parent"] = parent
        result[key] = [{name: row[source] for name, source in exposed.items()} for row in values[path[1:]]]
        check_catalog(result[key], where, collection)
    return result


def check_path(value, path, schema=None, *, stable=False):
    ensure(isinstance(path, str) and (not path or path.startswith("/")), "读取前提需要逻辑路径")
    for part in path.split("/")[1:]:
        if stable and isinstance(value, list):
            ensure(schema and schema.get("identity") and part.startswith("@") and KEY.fullmatch(part[1:]),
                   f"UnstablePath · {path} 必须用 identity 数组的 @稳定键")
        if schema is not None:
            schema = schema["items"] if isinstance(value, list) else schema.get("fields", {}).get(part)
        if isinstance(value, list) and part.startswith("@"):
            value = next((row for row in value if isinstance(row, dict) and row.get("$id") == part[1:]), None)
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part) and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, dict):
            value = value.get(part)
        else:
            value = None
        ensure(value is not None, f"读取前提 {path} 在初始逻辑中不存在")
    return value, schema


def identity_rows(value, path, schema):
    rows, field = check_path(value, path, schema)
    if schema is None:
        # Standalone editor with an explicit --values fixture but no target schema.
        ensure(isinstance(rows, list) and all(isinstance(r, dict) and isinstance(r.get("$id"), str)
               and KEY.fullmatch(r["$id"]) for r in rows) and len({r["$id"] for r in rows}) == len(rows),
               f"{path} 需要带唯一 $id 的 identity 数组")
    else:
        ensure(field and field["type"] == "array" and field.get("identity"), f"{path} 需要 identity 数组")
    return rows


def normalize(node, value, path, refs=None, *, logic=None, is_view=False):
    # References can point forward in the same list. Resolve them only after
    # every item has been normalized and assigned its persistent key.
    out = normalize_fields(node, value, path, None if is_view else refs)
    root = out if logic is None else logic
    targets = {}

    def keys(pattern, owner):
        tokens = pattern.split("/")
        ensure(len(tokens) > 1 and not tokens[0], f"local.target 无效 {pattern}")
        steps = tuple("@" + owner[t[1:-1]] if t.startswith("{") and t.endswith("}") else t
                      for t in tokens[1:])
        if steps not in targets:
            rows = root
            for part in steps:
                if isinstance(rows, dict):
                    rows = rows.get(part)
                elif isinstance(rows, list) and part.startswith("@"):
                    rows = next((row for row in rows if row["$id"] == part[1:]), None)
                else:
                    rows = None
            targets[steps] = {row["$id"] for row in rows} if isinstance(rows, list) else set()
        return targets[steps]

    def resolve(n, v, p, owner, fields):
        if n["type"] == "object":
            for k, child in n["fields"].items():
                v[k] = resolve(child, v[k], f"{p}/{k}", v, n["fields"])
        elif n["type"] == "array":
            for i, child in enumerate(v):
                v[i] = resolve(n["items"], child, f"{p}/{i}", owner, {})
        elif n["type"] == "local":
            if v and v not in keys(n["target"], owner):
                ensure(is_view, f"{p} 指向不存在的局部对象 {v}")
                return ""
            ensure(v or not n.get("required"), f"{p} 需要指定局部对象")
        elif n["type"] == "member":
            ensure(refs is not None, f"{p} 请求不接受 member")
            ensure(refs.schema is not None, f"{p} 的 member 需要 --lib 提供目标合成清单")
            source, key = n["source"], n["collection"]
            ensure(FIELD.fullmatch(key), f"{p} 集合名无效")
            if source.startswith("/"):
                source, owner, fields = source[1:], root, refs.schema["fields"]
            ensure(FIELD.fullmatch(source) and fields.get(source, {}).get("type") == "ref",
                   f"{p} 的 source 需要指向 ref")
            allowed = fields[source]["format"]
            candidates = [allowed] if isinstance(allowed, str) else allowed
            ensure(any(refs.allows(name, key) for name in candidates), f"{p} 来源格式均没有集合 {key}")
            ensure(not (is_view and n.get("required")), f"{p} 视图选择须可清空")
            i = owner[source]
            if v and not refs.contains(i, key, v):
                ensure(is_view, f"{p} 指向不存在的成员 {i}/{key}/@{v}")
                return ""
            ensure(v or not n.get("required"), f"{p} 需要指定成员")
        return v

    return resolve(node, out, path, {}, {})


def normalize_fields(node, value, path, refs):
    kind = node["type"]
    if value is None:
        value = node.get("default", {"string": "", "local": "", "member": "", "resource": "", "object": {}, "array": [], "boolean": False}.get(kind, 0))
    error = f"{path} 需要符合 {kind} 的值"
    if kind == "object":
        fields = node["fields"]
        ensure(isinstance(value, dict) and value.keys() <= fields.keys(), error + "，请检查字段名")
        return {k: normalize_fields(n, value.get(k), f"{path}/{k}", refs) for k, n in fields.items()}
    if kind == "array":
        ensure(isinstance(value, list) and node.get("minItems", 0) <= len(value) <= node.get("maxItems", math.inf), error)
        item = node["items"]
        if not node.get("identity"):
            return [normalize_fields(item, v, f"{path}/{i}", refs) for i, v in enumerate(value)]
        ensure(item["type"] == "object", f"{path} 开启 identity 时元素必须是对象")
        if "label" in node:
            ensure(item["fields"].get(node["label"], {}).get("type") == "string", f"{path} 的 label 需要字符串字段")
        rows, seen = [], set()
        for i, row in enumerate(value):
            ensure(isinstance(row, dict), f"{path}/{i} 需要对象")
            fields = row.copy()
            key = fields.pop("$id") if "$id" in fields else uuid.uuid4().hex
            ensure(isinstance(key, str) and KEY.fullmatch(key), f"{path}/{i}/$id 无效")
            ensure(key not in seen, f"{path}/{i}/$id 重复 {key}")
            seen.add(key)
            rows.append({"$id": key, **normalize_fields(item, fields, f"{path}/{i}", refs)})
        return rows
    if kind == "resource":
        ensure(refs is not None and isinstance(value, str), error)
        ensure(value or not node.get("required"), f"{path} 需要指定资源")
        if value:
            offer = refs.offers.get(value)
            ensure(offer, f"{path} 无资源 {value}，请用 --lib 提供相应包")
            ensure(offer["format"] == node["format"], f"{path} 资源格式不匹配")
            refs.resources.add(value)
    elif kind in ("local", "member"):
        ensure(isinstance(value, str) and (not value or KEY.fullmatch(value)), error)
    elif kind == "string":
        ensure(isinstance(value, str) and value in node.get("enum", [value]), error)
    elif kind == "boolean":
        ensure(type(value) is bool, error)
    elif kind in ("integer", "number", "asset", "ref"):
        ensure(type(value) in (int, float) and math.isfinite(value), error)
        ensure(node.get("min", -math.inf) <= value <= node.get("max", math.inf), error)
        if kind != "number":
            ensure(int(value) == value, error)
            value = int(value)
        if kind in ("asset", "ref"):
            ensure(refs is not None, f"{path} 视图或请求不接受 {kind}")
            ensure(int(node.get("required", False)) <= value < 2**53, error)
            if kind == "ref":
                refs.bind(value, node.get("format"), path)
            elif value:
                refs.asset.add(value)
    else:
        raise ValueError(f"{path} 未知类型 {kind}")
    return value


def action_args(action, params, refs, values, packages):
    """Normalize ordinary arguments and just the chosen implementation's options."""
    schema = action["args"]
    capability = action.get("capability")
    if capability:
        ensure(params is None or isinstance(params, dict), "args 需要对象")
        name = (params or {}).get("provider")
        ensure(name is not None and name != "", f"MissingProvider · args/provider · {capability}")
        ensure(isinstance(name, str) and name in packages, f"UnavailableProvider · {name} · 请用 --lib 提供实现")
        implementation = packages[name][1].get("implements", {}).get(capability)
        ensure(implementation, f"UnavailableProvider · {name} · {capability}")
        ensure(refs.formats.get(capability, {}).get("entry"), f"MissingDependency · 请用 --lib 提供格式 {capability}")
        schema = {**schema, "fields": {**schema["fields"], "provider": {"type": "string"},
                                        "options": implementation["args"]}}
    return normalize(schema, params, "args", refs, logic=values)


class Trial:
    def __init__(self, args, libs, request, refs, spec, values, source, *, media=True, instances=None):
        self.libs, self.refs = libs, refs
        self.spec, self.original, self.source = spec, values, source
        self.current = values
        self.values, self.memory, self.resources, self.mutable = {}, [], [], set()
        self.instances = instances or Instances(getattr(args, "memory_budget", Instances.DEFAULT_BUDGET))
        self.owns_instances = instances is None
        self.call_memory = None
        self.leases = {}
        self.output = None
        self.files = {}
        # A location query must not even open a supplied media fixture.
        self.reads = {k: fixture(v) for k, v in args.read} if media else {}
        self.assets = {k: Path(v).read_bytes() for k, v in args.asset} if media else {}
        self.reply = {}
        self.error = None
        self.deferred = None
        self.cancel_pending = getattr(args, "cancel_pending", False)
        self.theme = getattr(args, "appearance", None) or "light"
        self.snapshots, self.staged = {}, {}
        self.projection = None
        self.editor = args.editor.encode() if args.editor else None
        self.preview_input = args.input if args.draw else None
        self.ct = CT(49, None, self.keep(request), None)
        for name, signature in CALLS + EDITOR_CALLS + INSTANCE_CALLS + BOUND_CALLS:
            setattr(self.ct, name, signature(self.guarded(name, signature)))
        self.ctx = C.byref(self.ct)
        self.calls, self.owners = {}, {}
        self.selection = None

    def guarded(self, name, signature):
        # Python exceptions cannot cross a native callback. Remember the first.
        def call(*args):
            try:
                return getattr(self, name)(*args)
            except Exception as exc:
                self.error = self.error or f"{name} · {exc}"
                return None if signature._restype_ is None else 0
        return call

    def keep(self, obj, mutable=False, *, explicit_null=False):
        if obj is None and not explicit_null:
            return None
        self.values[id(obj)] = obj
        if mutable:
            self.mutable.add(id(obj))
        return id(obj)

    def edit(self, p, kind):
        ensure(p in self.mutable and isinstance(self.values[p], kind), "请先 clone 要修改的对象或数组")
        return self.values[p]

    def ptr(self, value):
        if isinstance(value, str):
            value = value.encode()
        buf = (C.c_char * len(value)).from_buffer(value) if isinstance(value, bytearray) else C.create_string_buffer(value)
        self.memory.append(buf)
        return C.addressof(buf)

    def kind(self, p):
        return {bool:1, int:2, float:2, str:3, dict:4, list:5, bytes:6, bytearray:6, Resource:7}.get(type(self.values.get(p)), 0)

    def get(self, p, key):
        if self.kind(p) == 4:
            field = key.decode()
            if field in self.values[p]:
                return self.keep(self.values[p][field], explicit_null=True)

    def at(self, p, i):
        if self.kind(p) == 5 and i < self.count(p):
            return self.keep(self.values[p][i], explicit_null=True)

    def byKey(self, p, key):
        if self.kind(p) == 5 and key:
            name = key.decode()
            for row in self.values[p]:
                if isinstance(row, dict) and row.get("$id") == name:
                    return self.keep(row)

    def setByKey(self, _, p, key, v):
        rows = self.edit(p, list)
        name = key.decode() if key else ""
        ensure(name and self.kind(v) == 4 and self.values[v].get("$id") == name, "替换行要保留原键")
        for i, row in enumerate(rows):
            if isinstance(row, dict) and row.get("$id") == name:
                rows[i] = self.values[v]
                return
        raise ValueError(f"找不到要替换的行 {name}")

    def count(self, p):
        return len(self.values[p]) if self.kind(p) in (4, 5) else 0

    def key(self, p, i):
        if self.kind(p) == 4 and i < self.count(p):
            return self.ptr(sorted(self.values[p])[i])

    def number(self, p):
        return float(self.values[p]) if self.kind(p) in (1, 2) else 0.0

    def text(self, p):
        if self.kind(p) == 3:
            return self.ptr(self.values[p])

    def data(self, p, size):
        data = self.values[p] if self.kind(p) == 6 else None
        if size:
            size[0] = len(data) if data is not None else 0
        if data is not None:
            return self.ptr(data)

    def num(self, _, v):
        ensure(math.isfinite(v), "数值必须有限")
        return self.keep(v)

    def boolean(self, _, v):
        return self.keep(bool(v))

    def str(self, _, v):
        return self.keep(v.decode())

    def object(self, _):
        return self.keep({}, True)

    def array(self, _):
        return self.keep([], True)

    def clone(self, _, p):
        ensure(self.kind(p) in (4, 5), "只能复制对象或数组")
        return self.keep(self.values[p].copy(), True)

    def put(self, _, p, key, v):
        obj = self.edit(p, dict)
        if v:
            obj[key.decode()] = self.values[v]
        else:
            obj.pop(key.decode(), None)

    def append(self, _, p, v):
        self.edit(p, list).append(self.values[v])

    def set(self, _, p, i, v):
        self.edit(p, list)[i] = self.values[v]

    def buffer(self, _, n, writable):
        buf = bytearray(n)
        if writable:
            writable[0] = self.ptr(buf)
        return self.keep(buf)

    def upstream(self, i):
        ensure(self.entry in ("ct_action", "ct_render", "ct_draw", "ct_interact"), f"{self.entry} 不可读取上游")
        ensure(i in self.refs.ref, f"合成 {i} 未声明")

    def format(self, _, i):
        self.upstream(i)
        return self.ptr(self.refs.names[i])

    def catalog(self, _, i, key):
        self.upstream(i)
        ensure(key, "catalog 需要集合名")
        return self.keep(self.refs.catalog(i, key.decode()))

    def catalogQuery(self, _, i, key, query):
        rows = self.catalog(_, i, key)
        return self.keep(query_rows(self.values[rows], self.values[query] if query else {}, catalog=True))

    def selectKeys(self, _, path, query):
        ensure(self.entry in ("ct_render", "ct_action", "ct_draw", "ct_interact"),
               f"{self.entry} 不可调用 selectKeys")
        ensure(path, "selectKeys 需要逻辑路径")
        path = path.decode()
        rows = identity_rows(self.current, path, self.refs.schema)
        selector = self.values[query] if query else {}
        keys = [row["$id"] for row in query_rows(rows, selector)]
        # A plugin can reuse and mutate the query object after this call.
        record = dict(path=path, query=copy.deepcopy(selector), keys=keys)
        if self.current is not self.original:
            original = identity_rows(self.original, path, self.refs.schema)
            initial = [r["$id"] for r in query_rows(original, selector)]
            if keys != initial:
                record["initialKeys"] = initial
        self.reply.setdefault("selectKeys", []).append(record)
        return self.keep(keys)

    def read(self, _, i, request):
        self.upstream(i)
        ensure(i in self.reads, f"请提供 --read {i}=JSON")
        fmt = self.refs.names[i]
        ensure(fmt in self.refs.formats, f"请用 --lib 提供上游格式 {fmt} 的声明")
        snapshot = projection_request(self.values[request or self.ct.request], self.refs.formats[fmt], nested=True)
        self.reply.setdefault("reads", []).append({"id": i, "request": snapshot})
        return self.keep(self.reads[i])

    def asset(self, _, i):
        ensure(self.entry in ("ct_action", "ct_render", "ct_draw", "ct_interact") and i in self.refs.asset, f"素材 {i} 未声明")
        ensure(i in self.assets, f"请提供 --asset {i}=文件")
        return self.keep(self.assets[i])

    def assetDigest(self, _, i):
        if self.error:
            return None
        data = self.values[self.asset(_, i)]
        return self.ptr(hashlib.sha256(data).hexdigest())

    def store(self, _, title, data):
        ensure(self.output is None, "导出文件时不能暂存素材")
        ensure(self.entry in ("ct_action", "ct_interact") and self.kind(data) == 6, "只有动作或交互可暂存字节")
        i = max([0, *self.assets, *self.reads, *self.refs.names, *self.refs.catalogs, *self.refs.asset]) + 1
        self.assets[i] = bytes(self.values[data])
        self.reply.setdefault("stored", []).append({"id": i, "title": title.decode(), **summary(self.assets[i])})
        return i

    def begin_output(self, directory):
        directory.mkdir()
        self.output = directory
        for name, signature in OUTPUT_CALLS:
            setattr(self.ct, name, signature(self.guarded(name, signature)))

    def outputWrite(self, _, name, offset, data, length):
        if self.error:
            return 0
        ensure(name and len(name) <= 255 and name not in (b".", b"..") and
               not any(ch in b"/\\:" or ch < 32 or ch == 127 for ch in name),
               "InvalidOutputName")
        name = name.decode()
        old = self.files.get(name, 0)
        ensure(offset <= old and offset + length < 2**63, "InvalidOutputOffset")
        ensure(data or not length, "InvalidOutputBuffer")
        with (self.output / name).open("r+b" if name in self.files else "xb") as f:
            f.seek(offset)
            if length:
                view = memoryview((C.c_char * length).from_address(data))
                ensure(f.write(view) == length, "文件写入不完整")
        self.files[name] = max(old, offset + length)
        return 1

    def outputReset(self, _):
        if self.error:
            return 0
        self.release_resources()
        for item in reversed(self.leases.values()):
            self.instances.release(item)
        self.leases.clear()
        self.memory.clear()
        self.values = self.output_roots.copy()
        self.values[self.ct.state].clear()
        self.mutable = {self.ct.state}
        self.reply["outputResets"] = self.reply.get("outputResets", 0) + 1
        return 1

    def bind(self, ctx, name, *, linked=False):
        owner = self.owners[ctx]
        if linked or name != owner["name"]:
            edge = "link" if linked else "requires"
            ensure(name in owner.get(edge, []), f"UndeclaredDependency · {owner['name']} · {edge} · {name}")
        return self.context(name)

    def context(self, name):
        ensure(name in self.packages, f"MissingDependency · 请用 --lib 提供 {name}")
        if name not in self.calls:
            # One ABI view per package, all borrowing this invocation's request,
            # state, leases, output, callbacks and temporary allocator.
            call = CT.from_buffer_copy(self.ct)
            self.calls[name] = call
            self.owners[C.addressof(call)] = self.packages[name][1]
        return C.addressof(self.calls[name])

    def linked(self, ctx, package):
        return self.bind(ctx, (package or b"").decode(), linked=True)

    def symbol(self, ctx, package, entry, bound):
        ensure(bound, "MissingBoundCall · symbol 需要 CT **bound")
        bound[0] = None
        ensure(entry and re.fullmatch(rb"[A-Za-z_][A-Za-z0-9_]*", entry), "InvalidSymbol")
        name = (package or b"").decode()
        if name.startswith("@"):
            capability = name[1:]
            ensure(self.entry == "ct_action" and ctx == C.addressof(self.ct) and self.selection
                   and capability == self.selection[0], f"UndeclaredCapability · {capability}")
            ensure(entry.decode() == self.refs.formats[capability]["entry"],
                   f"InvalidCapabilityEntry · {capability} · {entry.decode()}")
            name = self.selection[1]
            call = self.context(name)
        else:
            call = self.bind(ctx, name)
        module = self.libs.module(name)
        ensure(module, f"MissingDependency · {name} 没有可执行代码")
        try:
            function = module[entry.decode()]
        except AttributeError:
            raise ValueError(f"MissingSymbol · {name} · {entry.decode()}") from None
        address = C.cast(function, P).value
        bound[0] = call
        return address

    def file(self, ctx, package, path):
        """Looks in files/ next to the sources, where pack.py --files would take them from."""
        ensure(self.entry != "ct_locate", "UnsupportedPluginCallback · ct_locate 不可调用 file")
        ensure(self.entry != "ct_validate", "InvalidValidationCallback · ct_validate 不可调用 file")
        owner = self.owners[ctx]
        name = package.decode() if package else owner["name"]
        if "/" in name:
            ensure(name in self.refs.resources, f"{name} 需要已选择的 resource 字段")
            root = (self.packages[name.split('/')[0]][0].resolve() / "files").resolve()
            item = (root / self.refs.offers[name]["path"]).resolve()
            relative = (path or b"").decode()
            if relative and any(x in ("", ".", "..") or "\\" in x for x in relative.split("/")):
                return None
            found = (item / relative).resolve()
            valid = item.is_relative_to(root) and found.is_relative_to(item)
            return self.ptr(str(found)) if valid and found.exists() else None
        known = {owner["name"], *owner.get("requires", []), *owner.get("data", [])}
        for child in owner.get("requires", []):
            if child in self.packages:
                known.update(self.packages[child][1].get("data", []))
        ensure(name in known, f"UndeclaredDependency · {owner['name']} · file · {name}")
        if name not in self.packages:
            return None
        root = self.packages[name][0].resolve() / "files"
        found = (root / (path or b"").decode()).resolve()
        return self.ptr(str(found)) if found.exists() and found.is_relative_to(root) else None

    def fileDigest(self, ctx, package, path):
        if self.error or not self.file(ctx, package, path):
            return None
        name = package.decode().split("/", 1)[0] if package else self.owners[ctx]["name"]
        return self.ptr(self.libs.digest(name, *self.packages[name]))

    def fail(self, _, message):
        raise ValueError(message.decode())

    def cancelled(self, _):
        return 0  # no competing owner in this synchronous simulator

    def progress(self, _, amount, message):
        ensure(self.entry != "ct_locate", "InvalidLocationCallback · ct_locate 不可调用 progress")
        ensure(self.entry != "ct_validate", "InvalidValidationCallback · ct_validate 不可调用 progress")
        self.reply["progress"] = {"fraction": amount, "message": (message or b"").decode()}
        return 1

    def resource(self, _, name, ptr, cost, release, wait):
        ensure(self.entry != "ct_locate", "InvalidLocationCallback · ct_locate 不可调用 resource")
        ensure(name and ptr, "资源需要类型和句柄")
        resource = Resource(name.decode(), ptr, cost, release, wait)
        self.resources.append(resource)
        return self.keep(resource)

    def deviceHandle(self, _, p, name):
        ensure(self.entry != "ct_locate", "InvalidLocationCallback · ct_locate 不可读取资源句柄")
        item = self.values[p]
        ensure(isinstance(item, Resource) and name and item.name == name.decode(), "资源类型不匹配")
        return item.handle

    def handle(self, _, p, name):
        self.deviceHandle(_, p, name)
        item = self.values[p]
        if item.wait:
            F(None, P)(item.wait)(item.handle)
            item.wait = None
        return item.handle

    def pending(self, _, result, job, start, join):
        if self.error:
            return None
        ensure(self.entry == "ct_render" and not self.deferred, "仅可在 ct_render 末尾调用一次 pending")
        ensure(result in self.values and start and join, "pending 需要结果、启动及回收回调")
        self.deferred = result, job, start, join
        return result

    def ephemeral(self, _):
        ensure(self.entry == "ct_render", "仅可在 ct_render 中调用 ephemeral")
        self.reply["ephemeral"] = True

    def cacheAvailable(self, _):
        return 0  # No shared result cache in a single mock invocation.

    def restore(self, _, key, at, found):
        ensure(self.entry == "ct_render", "仅 ct_render 可恢复运算状态")
        if not (key and len(key) <= 128 and found):
            return None
        name = key.decode()
        position = max((n for k, n in self.snapshots if k == name and n <= at), default=None)
        if position is None:
            return None
        found[0] = position
        self.reply.setdefault("restored", []).append(dict(key=name, at=at, found=position))
        return self.keep(self.snapshots[name, position])

    def checkpoint(self, _, key, at, p):
        ensure(self.entry == "ct_render", "仅 ct_render 可保存运算状态")
        if not (key and len(key) <= 128 and self.kind(p) == 6 and 0 < len(self.values[p]) <= 1 << 20):
            return 0
        name = key.decode()
        self.staged[name, at] = bytes(self.values[p])
        self.reply.setdefault("staged", []).append(dict(key=name, at=at, bytes=len(self.values[p])))
        return 1

    def appearance(self, _):
        return self.keep(self.theme) if self.entry == "ct_draw" else None

    def acquireInstance(self, ctx, provider, kind, key, length, mode, hint, arg, create, destroy, shrink, output, status):
        if status:
            status[0] = INVALID
        if not output:
            return None
        output[0] = None
        if (self.error or not kind or len(kind) > 128 or length > 4096 or (length and not key) or mode not in (0, 1)
                or not create or not destroy):
            return None
        owner = self.owners[ctx]
        try:
            name = provider.decode() if provider is not None else owner["name"]
            kind = kind.decode()
        except UnicodeDecodeError:
            return None
        ensure(name == owner["name"] or name in owner.get("requires", []),
               f"UndeclaredDependency · {owner['name']} · acquireInstance · {name}")
        ensure(name in self.packages, f"MissingDependency · 请用 --lib 提供 {name}")
        # A package name selects exactly one implementation and dependency set in this invocation.
        identity = (name, kind, C.string_at(key, length) if length else b"", mode)
        self.reply["instances"] = self.instances.stats
        item, code = self.instances.borrow(identity, hint, arg, create, destroy, shrink)
        if status:
            status[0] = code
        if item is None:
            return None
        self.instances.serial += 1
        self.leases[self.instances.serial] = item
        output[0] = item.obj
        return self.instances.serial

    def releaseInstance(self, _, token):
        item = self.leases.pop(token, None)
        if item is not None:
            self.instances.release(item)

    def release_resources(self):
        for item in reversed(self.resources):
            if item.release:
                F(None, P)(item.release)(item.handle)
        self.resources.clear()

    def close(self):
        self.release_resources()
        if self.owns_instances:
            self.instances.close()

    def preview(self, _):
        ensure(self.entry == "ct_draw", "只有 ct_draw 可读取当前投影")
        if self.projection is None:
            # Do not share writable handles between drawing and rendering.
            outer, self.mutable = self.mutable, set()
            editor_request = self.ct.request
            try:
                if self.preview_input is not None:
                    self.projection = self.keep(self.preview_input)
                else:
                    lib = self.libs.module(self.spec["name"])
                    ensure(lib, f"预览需要 --lib 提供 {self.spec['name']} 的源码，或 --input 提供投影")
                    # Only evaluation inputs travel into ct_render.
                    self.ct.request = self.keep(self.projection_request)
                    self.projection = self.keep(self.invoke(lib, "ct_render", self.logic))
                self.reply["preview"] = True
            finally:
                self.ct.request = editor_request
                self.entry, self.mutable = "ct_draw", outer
        return self.projection

    def invoke(self, lib, entry, *args):
        self.entry = entry
        function = getattr(lib, entry)
        function.argtypes = [P, S, P, P] if entry == "ct_action" else [P] * (1 + len(args))
        function.restype = P
        # A nested preview runs as the target composition, without editor identity.
        saved = self.ct.editor, self.ct.state, self.call_memory, self.calls, self.owners
        self.ct.editor = self.editor if entry in ("ct_draw", "ct_interact") else None
        owner = self.source if self.ct.editor else self.spec
        self.calls, self.owners = {owner["name"]: self.ct}, {C.addressof(self.ct): owner}
        self.ct.state = self.keep({}, True) if entry in ("ct_render", "ct_action", "ct_play") else None
        if self.output is not None:
            self.output_roots = self.values.copy()
        self.call_memory = Memory(self.instances)
        self.ct.memory = self.call_memory.api
        try:
            # A nested preview cannot return the editor's leases. Release the
            # synchronous call's outstanding leases before starting a pending job.
            outer, self.leases = self.leases, {}
            try:
                result = function(self.ctx, *args)
            finally:
                for item in reversed(self.leases.values()):
                    self.instances.release(item)
                self.leases = outer
            if self.deferred:
                expected, job, start, join = self.deferred
                self.deferred = None
                complete(job, start, join, self.cancel_pending)
                ensure(result == expected, "ct_render 必须直接返回 pending 的结果")
                self.reply["pending"] = True
        finally:
            # A pending worker can use its call allocator through join.
            self.call_memory.close()
            self.ct.editor, self.ct.state, self.call_memory, self.calls, self.owners = saved
            self.ct.memory = self.call_memory.api if self.call_memory else None
            memory = self.instances.memory
            if memory["allocations"] or memory["denied"] or "instances" in self.reply:
                self.reply["memory"] = memory
            if "instances" in self.reply:
                self.reply["entries"] = [dict(provider=i.identity[0], kind=i.identity[1], pool=i.memory.snapshot)
                                         for i in self.instances.entries]
        ensure(not self.error, self.error)
        if entry == "ct_validate":
            ensure(not result, self.values.get(result, "校验失败"))
            return True
        ensure(result in self.values, f"{entry} 返回了空值或无效的 CTV")
        if self.output is not None:
            ensure(result == args[1], "导出时须原样返回 values")
            ensure(self.files, "MissingOutput")
            self.reply["files"] = [dict(name=name, bytes=size, sha256=pack.file_sha(self.output / name))
                                   for name, size in self.files.items()]
        if entry == "ct_render":
            fmt = self.refs.formats.get(self.spec["projection"], {})
            layout = fmt.get("present", "opaque")
            if layout != "opaque":
                check_display(entry, layout, self.values[result], self.values[self.ct.request], fmt)
        return self.values[result]


def choose_editor(source, args, libraries):
    name = source["name"]
    editors = {f"{name}/{k}": v for k, v in source.get("editors", {}).items()}
    ensure(editors, f"{name} 未声明 editors")
    if args.editor is None:
        args.editor = min(editors, key=lambda k: (not editors[k].get("primary"), k))
    ensure(args.editor in editors, f"{name} 没有编辑器 {args.editor}，可选 {'、'.join(sorted(editors))}")
    editor = editors[args.editor]
    if editor.get("bindings"):
        # One mock invocation models one editor in one view. Bindings use the
        # same --view fields as the live callback, without altering manifests.
        fields = dict(editor["schema"]["fields"])
        for field, binding in editor["bindings"].items():
            owner, key = binding["type"].split("/")
            ensure(owner == name or owner in libraries, f"请用 --lib 提供状态类型包 {owner}")
            manifest = source if owner == name else libraries[owner][1]
            fields[field] = manifest["viewTypes"][key]
        editor = dict(editor, schema=dict(editor["schema"], fields=fields))
    target = editor["target"]
    if target == name:
        spec = source
    else:
        if target not in libraries:
            ensure(isinstance(args.values, dict), f"请用 --values 提供 {target} 的完整逻辑，或用 --lib 提供目标包")
            return editor, {"name": target}
        spec = libraries[target][1]
    ensure("projection" in spec and "schema" in spec, f"{target} 需要声明合成")
    return editor, spec


def normalize_logic(spec, values, refs):
    if "schema" in spec:
        return normalize(spec["schema"], values, "values", refs)
    ensure(isinstance(values, dict), "values 需要对象")
    json.dumps(values, allow_nan=False)
    return values


def interact(trial, lib, editor, request, values, view, events, plot=None):
    ensure(editor.get("pointer") is True, "此编辑器未声明 pointer")
    ensure(isinstance(events, list) and len(events) >= 2, "--interact 需要一次完整手势")
    if plot is not None:
        check_draw_plot(plot, request)
    original = dict(values=values, view=view)
    gesture = {}
    last = None
    for i, point in enumerate(events):
        ensure(isinstance(point, dict) and point.keys() <= {"phase", "x", "y", "pressure"},
               f"事件 {i} 只接受 phase、x、y、pressure")
        phase = point.get("phase")
        if i == len(events)-1 and phase == "cancel":
            trial.reply.pop("stored", None)
            trial.reply.pop("actions", None)
            return dict(**original, cancelled=True)
        expected = "down" if i == 0 else "up" if i == len(events)-1 else "drag"
        ensure(phase == expected, f"事件 {i} 需要 {expected}")
        event = dict(request, pressure=1)
        event.pop("plot", None)
        if plot is not None:
            event["plot"] = plot
        event.update(point)
        for key in ("x", "y", "pressure"):
            v = event.get(key)
            ensure(type(v) in (float, int) and math.isfinite(v), f"事件 {i} 的 {key} 需要有限数值")
        ensure(0 <= event["pressure"] <= 1, f"事件 {i} 的压力超出 0 到 1")
        if 0 <= event["x"] < event["width"] and 0 <= event["y"] < event["height"]:
            last = event.copy()
        else:
            ensure(last is not None, "按下位置超出画布")
            if phase == "drag":
                continue
            event = dict(last, phase="up")
        # The next event borrows only normalized data and the pinned request.
        trial.close()
        trial.values.clear()
        trial.memory.clear()
        trial.mutable.clear()
        trial.keep(request)
        trial.current = values
        update = trial.invoke(lib, "ct_interact", trial.keep(values), trial.keep(view),
                              trial.keep(event), trial.keep(gesture))
        ensure(isinstance(update, dict) and update.keys() <= {"values", "action", "view", "gesture", "position"}
               and all(isinstance(item, dict) for item in update.values()),
               "ct_interact 只接受 values、action、view、gesture、position 对象")
        ensure("values" not in update or "action" not in update, "ct_interact 的 values 与 action 互斥")
        if "action" in update:
            action = update["action"]
            name, params = action.get("name"), action.get("args", {})
            ensure(action.keys() <= {"name", "args"} and isinstance(name, str) and NAME.fullmatch(name)
                   and isinstance(params, dict), "action 需要 name 和可选的 args 对象")
            json.dumps(params, allow_nan=False)
            if "schema" in trial.spec:
                operation = trial.spec.get("actions", {}).get(name)
                ensure(operation and not operation.get("background"), f"目标合成没有同步动作 {name}")
                # References in transient args do not belong to the next pointer event.
                refs = copy.copy(trial.refs)
                refs.ref, refs.asset, refs.names = refs.ref.copy(), refs.asset.copy(), refs.names.copy()
                refs.resources = refs.resources.copy()
                action_args(operation, params, refs, values, trial.packages)
            # Report the request. The mock never commits or executes a gesture's actions.
            trial.reply.setdefault("actions", []).append(dict(event=i, name=name, args=params))
        if "values" in update:
            trial.refs.ref.clear()
            trial.refs.asset.clear()
            trial.refs.resources.clear()
            values = normalize_logic(trial.spec, update["values"], trial.refs)
        if "view" in update or "values" in update:
            proposed = update.get("view", view)
            if "view" in update and editor.get("bindings"):
                proposed = {**{key: view[key] for key in editor["bindings"]}, **proposed}
            view = normalize(editor["schema"], proposed, "view", trial.refs,
                             logic=values, is_view=True)
        if "gesture" in update:
            gesture = update["gesture"]
            json.dumps(gesture, allow_nan=False)
    result = dict(values=values, view=view, cancelled=False)
    if "position" in update:
        # The only path out of the loop is the final up. A drag or a
        # cancelled gesture cannot move the observer's navigation point.
        json.dumps(update["position"], allow_nan=False)
        result["position"] = update["position"]
    return result


class Libraries(dict):
    """Keep the compiled package identities and hash attachments only on demand."""
    def __init__(self, packages):
        super().__init__()
        self.manifests = tuple(m for _, m in packages.values())
        self.bodies = {}
        self.digests = {}
        self.loaders = {}

    def module(self, name):
        if name not in self and name in self.loaders:
            self[name] = self.loaders[name](name)
        return self.get(name)

    def digest(self, name, directory, manifest):
        if name not in self.digests:
            if name not in self.bodies:
                # Data-only dependencies need no local dynamic library.
                self.bodies[name] = json.loads(pack._pack(directory, "native", manifest, self.manifests))["sha256"]
            files = pack.receipt_files(manifest, directory / "files")
            self.digests[name] = pack.package_digest(self.bodies[name], map(pack.file_sha, files))
        return self.digests[name]


def load_modules(temp, directory, source, libraries, spec):
    """Build once per package. Link only the declared closure into each local library."""
    packages = {source["name"]: (directory, source), **libraries}
    modules = {}
    libs = Libraries(packages)
    bodies = libs.bodies
    target = pack.native()
    suffix = ".dylib" if target.endswith("-macos") else ".so"

    def bitcode(name):
        if name not in modules:
            path, declaration = packages[name]
            path = path.resolve()
            previous = Path.cwd()
            try:
                # A cold Zig installation may bootstrap translate-c in the current directory.
                os.chdir(temp)
                # Use exactly the portable64 package the author will ship.
                # The local linker lowers this checked module for our machine.
                chosen, config = pack.build_options(path, "native")
                published = pack.target_manifest(declaration, chosen, config)
                archive = json.loads(pack._pack(path, "native", declaration, libs.manifests))
            except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                raise ValueError(f"{name} 打包失败 · {exc}") from exc
            finally:
                os.chdir(previous)
            ensure(json.loads(archive["manifest"]) == published, f"{name} 在编译时改动了清单")
            packages[name] = (path, published)
            bodies[name] = archive["sha256"]
            ensure(archive["bitcode"], f"{name} 需要 {'、'.join(pack.UNITS)} 中的一种源码")
            module = temp / f"module{len(modules)}.bc"
            module.write_bytes(base64.b64decode(archive["bitcode"], validate=True))
            modules[name] = module
        return modules[name]

    def load(root):
        linked, flags, stack = {}, [], []

        def include(name):
            ensure(name not in stack, "link 循环 " + " → ".join([*stack, name]))
            if name in linked:
                return
            linked[name] = bitcode(name)
            declaration = packages[name][1]
            stack.append(name)
            for child in declaration.get("link", []):
                ensure(child in packages, f"{name} 缺少 link 依赖 {child}，请用 --lib 指定源码目录")
                include(child)
            stack.pop()
            for framework in declaration.get("frameworks", []):
                flags.extend(["-framework", framework])

        include(root)
        objc = any((packages[name][0] / "plugin.m").is_file() or
                   pack.build_options(packages[name][0], "native")[1].get("bridge", "").endswith(".m")
                   for name in linked)
        if flags or objc:
            sysroot = pack.macos_sdk()
            flags[:0] = ["-isysroot", sysroot, "-F", sysroot / "System/Library/Frameworks",
                         "-L", sysroot / "usr/lib"]
        if objc:
            flags.append("-lobjc")
        out = modules[root].with_suffix(suffix)
        try:
            # On macOS Zig spells AArch64 "aarch64" and its Clang driver uses "arm64".
            subprocess.run([pack.ZIG, "cc", "-target", target, "-shared", "-O2", "-fPIC",
                            "-Wno-override-module", *linked.values(), *flags, "-o", out], cwd=temp, check=True)
            return C.CDLL(str(out))
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError(f"{root} 模拟链接或加载失败，相关包 {', '.join(linked)} · {exc}") from exc

    main = load(source["name"])
    libs[source["name"]] = main
    # A link edge is already compiled into its parent. Build an independent
    # image only when a bound symbol or a preview actually needs one.
    for name, (path, _) in libraries.items():
        if any((path / unit).is_file() for unit in pack.UNITS):
            libs.loaders[name] = load
    return main, libs


IMAGE_LAYOUT = {"width": 640, "height": 360}
AUDIO_LAYOUT = {"rate": 48000, "frames": 2048}
LAYOUT = {**IMAGE_LAYOUT, **AUDIO_LAYOUT}


def check_layout(request):
    for key in LAYOUT.keys() & request.keys():
        n = request[key]
        ensure(type(n) in (int, float) and 0 < n < 2**31 and n == int(n), f"InvalidRequestSize · {key}")
        request[key] = int(n)
    if "width" in request and "height" in request:
        ensure(request["width"] * request["height"] < 2**29, "InvalidRequestSize · 请求图像尺寸过大")


def projection_request(raw, fmt, *, nested=False):
    ensure(isinstance(raw, dict), "request 需要对象")
    schema = fmt.get("request")
    fields = schema["fields"] if schema else {}
    inputs = {}
    for key, value in raw.items():
        if key in fields:
            ensure(value is not None, f"request/{key} 不能为 null")
            inputs[key] = value
        elif not nested and key not in LAYOUT:
            raise ValueError(f"UnknownRequestField · request/{key}")
    request = normalize(schema, inputs, "request") if schema else {}
    check_layout(request)
    if fmt.get("present") in ("image", "av"):
        raster_bytes(request, fmt)
    return request


def output_request(base, raw, display):
    request = base.copy()
    for layout, kind in ((IMAGE_LAYOUT, "image"), (AUDIO_LAYOUT, "audio")):
        if display in (kind, "av"):
            for key, default in layout.items():
                request.setdefault(key, raw.get(key, default))
    check_layout(request)
    return request


def raster_bytes(request, fmt):
    """Full raster and, only for declared native raster windows, packed region."""
    w, h = request["width"], request["height"]
    sizes = {w*h*4}
    if not fmt or fmt.get("present") not in ("image", "av"):
        return sizes
    area = fmt.get("request", {}).get("fields", {}).get("region", {})
    if area.get("type") != "object" or any(area["fields"].get(k, {}).get("type") != "integer"
                                              for k in ("x", "y", "width", "height")):
        return sizes
    r = request["region"]
    dx, dy = w - r["x"], h - r["y"]
    rw, rh = r["width"] or dx, r["height"] or dy
    ensure(0 < rw <= dx <= w and 0 < rh <= dy <= h, "InvalidImageRegion · region 超出画幅")
    sizes.add(4*rw*rh)
    return sizes


def check_draw_bounds(item, request, where):
    for start, extent, limit in (("x", "w", "width"), ("y", "h", "height")):
        x, w = item.get(start), item.get(extent)
        ensure(location_number(x) and location_number(w) and 0 <= x < x + w <= request[limit],
               f"{where}/{start}、{extent} 需要非空图内区间")


def check_draw_plot(plot, request):
    where = "ct_draw/plot"
    ensure(isinstance(plot, dict) and plot.get("mapping") in ("linear", "log", "pick"),
           f"{where}/mapping 需要 linear、log 或 pick")
    fields = {"x", "y", "w", "h", "mapping"}
    check_draw_bounds(plot, request, where)
    if plot["mapping"] != "pick":
        fields.update(("a", "b"))
        a, b = plot.get("a"), plot.get("b")
        ensure(location_number(a) and location_number(b) and float(a) != float(b),
               f"{where} 需要两个不同的有限端点")
        ensure(plot["mapping"] != "log" or min(a, b) > 0, f"{where} 对数轴需要两个正端点")
    ensure(plot.keys() == fields, f"{where} 含多余的字段")


def check_draw_targets(value, request):
    ensure("output" in value and value.keys() <= {"output", "targets", "plot"}
           and ("plot" in value or "targets" in value), "ct_draw 需要 output，以及 targets 和 plot 中的至少一项")
    if "plot" in value:
        check_draw_plot(value["plot"], request)
    if "targets" not in value:
        return
    ensure(isinstance(value["targets"], list), "ct_draw/targets 需要数组")
    seen = set()
    for index, item in enumerate(value["targets"]):
        where = f"ct_draw/targets/{index}"
        ensure(isinstance(item, dict) and item.keys() <=
               {"key", "action", "x", "y", "w", "h", "label", "unit", "value"},
               f"{where} 需要目标对象")
        for name in ("key", "action", "unit", "label"):
            if name in ("unit", "label") and name not in item:
                continue
            ensure(type(item.get(name)) is str and item[name] and "\0" not in item[name],
                   f"{where}/{name} 需要非空字符串")
        identity = item["key"], item["action"]
        ensure(identity not in seen, f"{where} 重复的 key 和 action")
        seen.add(identity)
        if "value" in item:
            ensure(type(item["value"]) in (str, bool) or location_number(item["value"]),
                   f"{where}/value 需要有限数、字符串或布尔值")
        check_draw_bounds(item, request, where)


def supports_signal(fmt):
    # preflight already checks the exact AV selector enum and default.
    return fmt.get("present") == "av" and "signal" in fmt.get("request", {}).get("fields", {})


def check_display(entry, display, value, request, fmt=None):
    if display == "av":
        signal = request.get("signal", "both") if supports_signal(fmt or {}) else "both"
        keys = ("image", "audio") if signal == "both" else (signal,)
        ensure(isinstance(value, dict) and set(value) == set(keys), f"{entry} 的 av 需要 {' 和 '.join(keys)}")
        for key in keys:
            check_display(entry, key, value[key], request, fmt)
    elif display == "image":
        sizes = raster_bytes(request, fmt if entry == "ct_render" else None)
        ensure(isinstance(value, (bytes, bytearray)) and len(value) in sizes,
               f"{entry} 需要与请求尺寸匹配的 RGBA 图像")
    elif display == "audio":
        ensure(isinstance(value, dict) and set(value) == {"pcm", "channels", "latency"},
               "audio 需要 pcm、channels 和 latency")
        for key in ("channels", "latency"):
            n = value[key]
            ensure(type(n) in (int, float) and n == int(n) and n >= (key == "channels"), f"audio/{key} 无效")
        ensure(isinstance(value["pcm"], (bytes, bytearray)) and
               len(value["pcm"]) == request["frames"] * value["channels"] * 4, "PCM 长度不符")
    elif display == "bytes":
        ensure(isinstance(value, (bytes, bytearray)), f"{entry} 需要字节")
    elif display == "value":
        ensure(isinstance(value, (dict, list)), f"{entry} 需要 JSON 对象或数组")
        json.dumps(value, allow_nan=False)
    else:
        raise ValueError(f"{entry} 无法展示 {display}")


def location_number(value):
    return (type(value) is int and -(2**63) <= value < 2**63 or
            type(value) is float and math.isfinite(value))


def location_fields(obj, schema, reason):
    """Validate the shared field declarations before checking cross-field semantics."""
    fields = schema["properties"]
    ensure(isinstance(obj, dict) and obj.keys() <= fields.keys() and
           obj.keys() >= set(schema["required"]), reason)
    for key, value in obj.items():
        field = fields[key]
        kind = field["type"]
        detail = f"{reason}/{key}"
        if kind == "object":
            if "properties" in field:
                location_fields(value, field, "InvalidLocationMember")
            else:
                ensure(isinstance(value, dict), detail)
                json.dumps(value, allow_nan=False)
        elif kind == "string":
            ensure(isinstance(value, str) and ("enum" not in field or value in field["enum"])
                   and ("pattern" not in field or re.fullmatch(field["pattern"], value)),
                   {"branch": "InvalidLocationBranch", "label": "InvalidLocationLabel",
                    "signal": "InvalidSignalSelector"}.get(key, detail))
        elif kind == "boolean":
            ensure(type(value) is bool, f"ExpectedBoolean · {key}")
        elif kind == "number":
            ensure(location_number(value) and value >= field.get("minimum", -math.inf), detail)
        elif kind == "integer":
            ensure(location_number(value) and value == int(value)
                   and field["minimum"] <= value <= field["maximum"], f"InvalidRequestSize · {key}")
        else:
            raise ValueError(f"定位字段 {key} 尚未声明模拟规则")


def location_request(path, raw):
    fields = protocol.LOCATION["properties"]
    location_fields(raw, protocol.LOCATION, "InvalidLocationRequest")
    q = {k: f["default"] for k, f in fields.items() if "default" in f}
    q.update(raw, path=path)
    q.setdefault("position", {})
    return q


def check_positions(result, q):
    ensure(isinstance(result, list), "InvalidLocationResult · ct_locate 需要返回数组")
    for i, pos in enumerate(result):
        reason = f"InvalidLocationResult · positions/{i}"
        location_fields(pos, protocol.POSITION, reason)
        if "branch" in q:
            ensure(pos.get("branch") == q["branch"], f"InvalidLocationBranch · positions/{i}/branch")


def location_member(obj, upstream, source, spec, refs, values):
    if "member" not in obj:
        return
    member = obj["member"]
    name, key = member["collection"], member["key"]
    if upstream:
        found = refs.contains(source, name, key)
    else:
        binding = spec.get("publish", {}).get(name)
        if binding and "source" in binding:
            found = refs.contains(values[binding["source"][1:]], name, key)
        else:
            found = binding and any(row["$id"] == key for row in values[binding["path"][1:]])
    ensure(found, f"MissingLocationMember · {name}/{key}")


def locate(args, temp, spec, libraries, refs, values):
    path = args.locate
    ensure(path.startswith("/"), "InvalidReferencePath · --locate 需要从逻辑根起算的路径")
    source, field = check_path(values, path, spec["schema"], stable=True)
    ensure(field and field["type"] == "ref", f"NotReference · {path}")
    ensure(source in refs.ref, f"MissingComposition · {path} 没有绑定来源")
    owner = args.id
    if owner is None:
        owner = next(i for i in range(1, len(refs.ref) + 2) if i not in refs.ref)
    ensure(0 < owner < 2**53 and owner not in refs.ref, "--id 需要有效的合成编号且不能引用自己")
    ensure(0 <= args.revision < 2**63, "--revision 需要非负整数")
    mode = field.get("locate", "unknown")
    q = location_request(path, args.request)
    location_member(q, q["reverse"], source, spec, refs, values)
    entry, positions = "locate", []
    if mode == "identity" and "branch" not in q:
        hit = dict(position=q["position"])
        member = q.get("member")
        if member and spec.get("publish", {}).get(member["collection"], {}).get("source") == path:
            hit["member"] = member
            location_member(hit, not q["reverse"], source, spec, refs, values)
        positions.append(hit)
    elif mode == "custom":
        entry = "ct_locate"
        lib, libs = load_modules(temp, args.directory, spec, libraries, spec)
        trial = Trial(args, libs, q, refs, spec, values, spec, media=False)
        trial.packages = {spec["name"]: (args.directory, spec), **libraries}
        try:
            positions = trial.invoke(lib, entry, trial.keep(values))
            check_positions(positions, q)
            for pos in positions:
                location_member(pos, not q["reverse"], source, spec, refs, values)
        finally:
            trial.close()
    return dict(entry=entry, result=dict(id=owner, revision=args.revision, source=source,
                                        path=path, mode=mode, positions=positions))


def run_service(args, temp, source, libraries, refs):
    ensure(args.service in source.get("services", []), f"{source['name']} 未声明服务 {args.service}")
    ensure(not (args.read or args.asset or args.format or args.catalog or args.request
                or args.values is not None or args.cancel_pending), "服务只接收 --input 的 JSON 输入")
    json.dumps(args.input, allow_nan=False)
    lib, libs = load_modules(temp, args.directory, source, libraries, source)
    request = {"service": args.service}
    trial = Trial(args, libs, request, refs, source, None, source, media=False)
    trial.packages = {source["name"]: (args.directory, source), **libraries}
    try:
        # An explicit JSON null is still an input value. Leave C NULL for failure.
        result = trial.invoke(lib, "ct_service", trial.keep(args.input, explicit_null=True))
        try:
            json.dumps(result, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("ct_service 只能返回 JSON，不能交付缓冲区或设备资源") from exc
        return dict(entry="ct_service", result=result, **trial.reply)
    finally:
        trial.close()


def run(args, temp):
    for path in args.lib:
        ensure(path.is_dir(), f"mock.py --lib 需要依赖的源码目录，只有 {path} 时可用 pack.py 和真实宿主验证")
    manifests, _ = pack.preflight(args.directory, args.lib)
    source = manifests[0]
    libraries, formats = {}, dict(source.get("formats", {}))
    for path, m in zip(args.lib, manifests[1:]):
        libraries[m["name"]] = (path, m)
        formats.update(m.get("formats", {}))
    editing = args.draw or args.interact is not None
    editor, spec = choose_editor(source, args, libraries) if editing else (None, source)
    entry = "ct_action" if args.action else "ct_validate" if args.validate else "ct_play" if args.play else "ct_render"
    packages = {source["name"]: (args.directory, source), **libraries}
    refs = Sources(args, spec, formats)
    for m in manifests:
        refs.offers.update({m["name"] + "/" + k: v for k, v in m.get("exports", {}).items()})
    if args.service is not None:
        return run_service(args, temp, source, libraries, refs)
    if not editing and not args.play:
        ensure("schema" in spec, f"{spec['name']} 未声明合成，请选择 --draw、--interact、--play 或 --service")
    values = {} if args.play and args.input is not None else normalize_logic(spec, args.values, refs)
    if args.locate is not None:
        return locate(args, temp, spec, libraries, refs, values)
    fmt = spec["player"]["for"] if args.play else spec.get("projection")
    ensure(isinstance(args.request, dict), "request 需要对象")
    raw = args.request.copy()
    ensure("position" not in raw, "编辑位置须由 --position 提供，不能写入投影的 --request")
    if editing and "scale" in raw:
        n = raw.pop("scale")
        ensure(type(n) in (int, float) and .5 <= n <= 8, "request/scale 取 0.5 至 8")
    # A standalone editor can have explicit fixture values and no target.
    if fmt is not None and not args.validate:
        ensure(fmt in formats, f"请用 --lib 提供格式 {fmt} 的声明")
    target = formats.get(fmt, {})
    monitor_audio = (args.draw and editor.get("presentation", {}).get("monitor", False)
                     and raw.get("signal") == "audio")
    # A monitor can audition a target that has no signal selector of its own.
    if monitor_audio and not supports_signal(target):
        raw.pop("signal")
    base = projection_request(raw, target)
    display = editor["as"] if editing else spec["player"]["as"] if args.play else None
    if monitor_audio:
        display = "audio"
    request = output_request(base, raw, display) if display else base
    if monitor_audio:
        request["signal"] = "audio"
    if editing and "scale" in args.request:
        request["scale"] = args.request["scale"]
    if args.action:
        action = spec["actions"][args.action]
        if getattr(args, "output", False):
            ensure(action.get("output"), "OutputNotSupported")
        params = action_args(action, args.args, refs, values, packages)
    if editing:
        position = {} if monitor_audio else getattr(args, "position", {})
        ensure(isinstance(position, dict), "--position 需要对象")
        json.dumps(position, allow_nan=False)
        request["position"] = position
        view = normalize(editor["schema"], args.view, "view", refs, logic=values, is_view=True)
        entry = "ct_draw" if args.draw else "ct_interact"
    lib, libs = load_modules(temp, args.directory, source, libraries, spec)
    trial = Trial(args, libs, None if args.validate else request, refs, spec, values, source)
    trial.projection_request = base
    trial.packages = packages
    try:
        # Same inputs, independent calls. Only snapshots and explicitly
        # registered instances may survive a warmup.
        for patch in getattr(args, "warmup", []):
            ensure(isinstance(patch, dict), "--warmup 需要请求字段对象，传 {} 可沿用正式请求")
            ensure("position" not in patch, "编辑位置不能写入预热请求")
            q = projection_request({**raw, **patch}, target)
            warm = Trial(args, libs, q, refs, spec, values, source, instances=trial.instances)
            warm.projection_request = q
            warm.packages = trial.packages
            warm.snapshots = trial.snapshots
            try:
                warm.invoke(lib, entry, warm.keep(values))
                if "instances" in warm.reply:
                    trial.reply["instances"] = trial.instances.stats
                if not warm.reply.get("ephemeral"):
                    trial.snapshots.update(warm.staged)
            finally:
                warm.close()
        if getattr(args, "shrink", False):
            before = trial.instances.reserved
            trial.reply["shrunk"] = trial.instances.shrink_idle()
            trial.reply["shrunkBytes"] = max(0, before - trial.instances.reserved)
        if editing:
            trial.reply["editor"] = args.editor
        if args.action:
            if getattr(args, "output", False):
                trial.begin_output(temp / "output")
            if "capability" in action:
                trial.selection = action["capability"], params["provider"]
            value = trial.invoke(lib, entry, args.action.encode(), trial.keep(values), trial.keep(params))
            value = normalize(spec["schema"], value, "result", refs)
        elif args.play:
            value = args.input
            if value is None:
                ensure(fmt == spec.get("projection"), "请选择 --input 指定播放器输入")
                trial.ct.request = trial.keep(base)
                value = trial.invoke(lib, "ct_render", trial.keep(values))
                trial.ct.request = trial.keep(request)
                trial.mutable.clear()
            value = trial.invoke(lib, entry, trial.keep(value))
            check_display(entry, spec["player"]["as"], value, request, formats.get(fmt))
        elif args.draw:
            trial.logic = trial.keep(values)
            value = trial.invoke(lib, entry, trial.logic, trial.keep(view))
            if isinstance(value, dict) and value.keys() & {"output", "targets", "plot"}:
                ensure(display != "audio", "ct_draw 只取声音时须直接返回 audio 值")
                check_draw_targets(value, request)
                ensure(display == "image" or isinstance(value["output"], dict) and "image" in value["output"],
                       "ct_draw 仅可为含图像的结果返回 targets 或 plot")
                for field in ("targets", "plot"):
                    if field in value:
                        trial.reply[field] = value[field]
                value = value["output"]
            check_display(entry, display, value, request, target)
        elif args.interact is not None:
            value = interact(trial, lib, editor, request, values, view, args.interact, args.plot)
        else:
            value = trial.invoke(lib, entry, trial.keep(values))
        if "schema" in spec and not (args.play and args.input is not None):
            final = value if args.action else value["values"] if args.interact is not None else values
            catalog = published(spec, formats, final, refs)
            if catalog:
                trial.reply["catalog"] = catalog
        return dict(entry=entry, result=value, **trial.reply)
    finally:
        trial.close()


def pair(text):
    num, value = text.split("=", 1)
    return int(num), value


def main(temp):
    p = argparse.ArgumentParser(description="用 Zig 编译并模拟 ABI 49 插件，默认调用 ct_render")
    p.add_argument("directory", type=Path)
    p.add_argument("--lib", action="append", type=Path, default=[], help="依赖的包目录，可重复")
    p.add_argument("--read", action="append", type=pair, default=[], metavar="ID=JSON")
    p.add_argument("--format", action="append", type=pair, default=[], metavar="ID=NAME", help="上游合成的投影格式")
    p.add_argument("--catalog", action="append", type=pair, default=[], metavar="ID=JSON", help="上游合成的公开集合目录")
    p.add_argument("--asset", action="append", type=pair, default=[], metavar="ID=PATH")
    p.add_argument("--values", type=json.loads, help="逻辑值 JSON")
    p.add_argument("--request", type=json.loads, default={}, help="观察参数 JSON")
    p.add_argument("--cancel-pending", action="store_true", help="让异步任务从启动起就收到取消信号")
    p.add_argument("--memory-budget", type=int, default=Instances.DEFAULT_BUDGET, metavar="BYTES",
                   help="实例保留预算，默认 128 MiB，0 禁止创建实例。普通调用的临时分配单独计量")
    p.add_argument("--warmup", type=json.loads, action="append", default=[], metavar="JSON",
                   help="用请求字段对象覆盖正式请求的同名字段，先调用一次 ct_render。{} 表示原请求，可重复")
    p.add_argument("--shrink", action="store_true",
                   help="所有 warmup 完成之后、正式取样之前，请求闲置实例收缩一次")
    p.add_argument("--appearance", choices=["light", "dark"], help="仅 --draw，默认 light")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--action", help="动作名")
    mode.add_argument("--locate", metavar="PATH", help="按 ref 稳定路径查询位置，例如 /tracks/@a/source")
    p.add_argument("--id", type=int, help="定位时模拟的引用者编号，默认取首个可用正整数")
    p.add_argument("--revision", type=int, help="定位时模拟的修订号，默认 0")
    p.add_argument("--args", type=json.loads, help="动作参数 JSON")
    p.add_argument("--output", action="store_true", help="在临时目录试跑文件导出，报告每份文件的长度和摘要")
    mode.add_argument("--play", action="store_true", help="调用播放器")
    mode.add_argument("--draw", action="store_true", help="绘制编辑界面，按需计算投影")
    mode.add_argument("--interact", type=json.loads, help="试跑一次完整手势，传入事件数组")
    p.add_argument("--plot", type=json.loads, help="仅 --interact，传入 --draw 返回的原图绘图区 JSON 对象")
    p.add_argument("--editor", help="编辑器完整标识，格式为 包名/本地键")
    p.add_argument("--view", type=json.loads, help="编辑器视图值 JSON")
    p.add_argument("--position", type=json.loads, default=argparse.SUPPRESS, help="只由编辑器读取的具名视图位置 JSON 对象")
    mode.add_argument("--service", metavar="NAME", help="调用插件声明的服务，输入和返回值均为 JSON")
    p.add_argument("--input", help="传给服务、播放器或编辑器 preview 的 JSON")
    mode.add_argument("--validate", action="store_true", help="直接执行可选 ct_validate")
    opt = p.parse_args()
    if opt.shrink and not opt.warmup:
        p.error("--shrink 需要先指定 --warmup")
    if not 0 <= opt.memory_budget <= sys.maxsize:
        p.error("--memory-budget 需要 0 至 2^63−1 的整数字节数")
    if opt.warmup and (opt.action or opt.validate or opt.play or opt.service is not None or opt.locate is not None or
                       opt.draw or opt.interact is not None):
        p.error("--warmup 只用于普通 ct_render")
    if opt.appearance and not opt.draw:
        p.error("--appearance 只用于 --draw")
    if opt.plot is not None and opt.interact is None:
        p.error("--plot 只用于 --interact")
    if opt.locate is None and (opt.id is not None or opt.revision is not None):
        p.error("--id 和 --revision 只用于 --locate")
    if opt.revision is None:
        opt.revision = 0
    if opt.input is not None and not (opt.play or opt.draw or opt.service is not None):
        p.error("--input 需要 --play、--draw 或 --service")
    if opt.args is not None and not opt.action:
        p.error("--args 需要 --action")
    if opt.output and not opt.action:
        p.error("--output 需要 --action")
    if (opt.view is not None or opt.editor is not None or hasattr(opt, "position")) and not (opt.draw or opt.interact is not None):
        p.error("--view、--editor 和 --position 需要 --draw 或 --interact")
    try:
        if opt.input is not None:
            # Services treat {"$file": ...} as ordinary JSON, never as a fixture.
            opt.input = json.loads(opt.input, object_pairs_hook=pack.unique_object) if opt.service is not None else fixture(opt.input)
        result = run(opt, Path(temp).resolve())
        print(json.dumps(result, default=summary, ensure_ascii=False, allow_nan=False))
    except (ValueError, AttributeError, TypeError, LookupError, OSError, OverflowError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Let the parent own temporary files even if the author’s native code crashes.
    if sys.argv[1:2] == ["--_trial"] and len(sys.argv) >= 3:
        del sys.argv[1]
        sys.exit(main(sys.argv.pop(1)))
    with tempfile.TemporaryDirectory(dir=os.environ.get("CUTRANS_SCRATCH_DIR")) as temp:
        child = subprocess.run([sys.executable, "-B", __file__, "--_trial", temp, *sys.argv[1:]])
        if child.returncode < 0:
            print(json.dumps({"error": f"模拟进程被信号 {-child.returncode} 终止"}, ensure_ascii=False), file=sys.stderr)
            sys.exit(1)
        sys.exit(child.returncode)
