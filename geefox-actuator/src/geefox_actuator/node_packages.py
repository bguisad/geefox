"""Versioned local packages for callable GFlow fragments."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field

from geefox_actuator.engine.resolver import iter_binding_references
from geefox_actuator.models.ir import FieldSchema, GFlowWorkflow, TypeDescriptor
from geefox_actuator.protocol import get_node_spec_map, load_node_specs

MAX_PACKAGE_BYTES = 4 * 1024 * 1024
NODE_ID = r"custom\.(?:[a-z][a-z0-9_]*\.)+[a-z][a-z0-9_]*"
VERSION = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
TYPE = re.compile(rf"{NODE_ID}@{VERSION}")
KEY = r"^[a-zA-Z_][a-zA-Z_0-9]*$"
# These nodes depend on the enclosing task or execute code supplied by the author.
TASK_NODES = {"flow.start", "output.emit", "code.script"}
FILES = {"manifest.json", "node.json", "graph.gflow.json"}


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formatVersion: Literal[1] = 1
    coreContract: Literal["1.0"] = "1.0"
    implementation: Literal["composite"] = "composite"
    id: str = Field(pattern=rf"^{NODE_ID}$", max_length=120)
    version: str = Field(pattern=rf"^{VERSION}$", max_length=32)
    dependencies: list[str] = Field(default_factory=list, max_length=128)
    dependencyDigests: dict[str, str] = Field(default_factory=dict)


class Parameter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=KEY, max_length=64)
    label: str = Field(min_length=1, max_length=100)
    kind: Literal["string", "number", "boolean", "locator", "json", "any"] = "any"
    required: bool = False
    default: Any = None


class PublicOutput(FieldSchema):
    name: str = Field(pattern=KEY, max_length=64)
    path: str = Field(pattern=r"^\$?\w+(?:\.\w+|\[\d+\])*$", max_length=240)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    category: str = "data"
    keywords: list[str] = Field(default_factory=list, max_length=30)
    requiresPage: bool = False
    params: list[Parameter] = Field(default_factory=list, max_length=100)
    outputs: list[PublicOutput] = Field(default_factory=list, max_length=100)
    entryId: str
    exitId: str


class NodePackage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: Manifest
    node: Contract
    graph: GFlowWorkflow

    @property
    def type(self) -> str:
        return f"{self.manifest.id}@{self.manifest.version}"

    @property
    def digest(self) -> str:
        content = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False, allow_nan=False)
        return hashlib.sha256(content.encode()).hexdigest()

    def spec(self, *, available: bool, preferred: bool) -> dict[str, Any]:
        return {
            "type": self.type, "packageId": self.manifest.id, "packageVersion": self.manifest.version,
            "digest": self.digest, "available": available, "preferred": preferred,
            "label": self.node.label, "description": self.node.description, "category": self.node.category,
            "keywords": self.node.keywords, "defaultSlug": self.manifest.id.rsplit(".", 1)[1],
            "hasInput": True, "outputHandles": [{"id": "out", "label": "完成"}],
            "params": [param.model_dump() for param in self.node.params],
            "defaultConfig": {param.key: param.default for param in self.node.params if param.default is not None},
            "outputSchema": {"type": "object", "properties": [
                output.model_dump(exclude={"path"}) for output in self.node.outputs
            ]},
            "requiresPage": self.node.requiresPage, "dependencies": self.manifest.dependencies,
        }

    def encode(self) -> bytes:
        data = io.BytesIO()
        size = 0
        with ZipFile(data, "w", ZIP_DEFLATED) as archive:
            for section, value in self.model_dump(mode="json").items():
                file = {"manifest": "manifest.json", "node": "node.json", "graph": "graph.gflow.json"}[section]
                content = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
                size += len(content)
                if size > MAX_PACKAGE_BYTES:
                    raise ValueError("节点包解压内容超过大小限制。")
                archive.writestr(file, content)
        encoded = data.getvalue()
        if len(encoded) > MAX_PACKAGE_BYTES:
            raise ValueError("节点包超过大小限制。")
        return encoded

    @classmethod
    def decode(cls, data: bytes) -> NodePackage:
        if len(data) > MAX_PACKAGE_BYTES:
            raise ValueError("节点包超过大小限制。")
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                infos = archive.infolist()
                if (len(infos) != len(FILES) or {item.filename for item in infos} != FILES
                    or sum(item.file_size for item in infos) > MAX_PACKAGE_BYTES):
                    raise ValueError("节点包文件结构或大小无效。")
                return cls(manifest=json.loads(archive.read("manifest.json")),
                           node=json.loads(archive.read("node.json")), graph=json.loads(archive.read("graph.gflow.json")))
        except (BadZipFile, OSError, RuntimeError, NotImplementedError, RecursionError, zlib.error) as exc:
            raise ValueError("无法读取此 .gfn 节点包。") from exc


def validate_value(value: Any, kind: str, label: str, required: bool = False) -> None:
    if value is None:
        if required:
            raise ValueError(f"「{label}」缺少必填值。")
        return
    types = {"string": str, "url": str, "number": (int, float), "boolean": bool,
             "object": dict, "array": list, "locator": (str, dict)}
    if kind in types and (not isinstance(value, types[kind]) or kind == "number" and isinstance(value, bool)):
        raise ValueError(f"「{label}」需要 {kind} 类型。")


def validate_output(value: Any, schema: FieldSchema | TypeDescriptor, path: str) -> None:
    validate_value(value, schema.type, path, getattr(schema, "required", False))
    if schema.type == "object" and isinstance(value, dict):
        for field in schema.properties:
            validate_output(value.get(field.name), field, f"{path}.{field.name}")
    if schema.type == "array" and isinstance(value, list) and schema.items:
        for index, item in enumerate(value):
            validate_output(item, schema.items, f"{path}[{index}]")


def validate_package(package: NodePackage) -> None:
    spec_map = get_node_spec_map()
    graph, contract = package.graph, package.node
    nodes = {node.id: node for node in graph.nodes}
    ports = {node.slug: node for node in graph.nodes}
    params = {param.key for param in contract.params}
    if contract.category not in {entry["key"] for entry in load_node_specs()["categories"]}:
        raise ValueError("节点分类不受支持。")
    if not nodes or len(nodes) > 250 or len(nodes) != len(graph.nodes) or len(ports) != len(nodes):
        raise ValueError("子图须有 1 到 250 个节点，且节点 ID 和变量名各自唯一。")
    if graph.inputs or graph.version != "1.0":
        raise ValueError("子图输入由节点契约声明，子图须使用 GFlow 1.0。")
    if len(params) != len(contract.params) or len({output.name for output in contract.outputs}) != len(contract.outputs):
        raise ValueError("公开输入或输出的字段名重复。")
    if (nodes.keys() & ports.keys()) - {node.id for node in nodes.values() if node.id == node.slug}:
        raise ValueError("节点 ID 与其他节点的变量名冲突。")
    for param in contract.params:
        validate_value(param.default, param.kind, param.label)

    deps = {node.type for node in graph.nodes if TYPE.fullmatch(node.type)}
    if (deps != set(package.manifest.dependencies) or deps != set(package.manifest.dependencyDigests)
        or package.type in deps):
        raise ValueError("节点包依赖须与子图一致，且不能引用自身。")
    for node in graph.nodes:
        if node.disabled or node.type in TASK_NODES or node.type not in spec_map and node.type not in deps:
            raise ValueError(f"「{node.label}」不能用于封装节点。")
        ancestors: set[str] = set()
        parent = node.parentId
        while parent:
            owner = nodes.get(parent)
            if not owner or parent in ancestors or parent == node.id or not spec_map.get(owner.type, {}).get("isContainer"):
                raise ValueError(f"「{node.label}」的容器作用域无效。")
            ancestors.add(parent)
            parent = owner.parentId
        if node.type == "control.loop_exit" and not any(nodes[n].type == "control.loop" for n in ancestors):
            raise ValueError(f"「{node.label}」须位于封装内部的循环中。")
        for field, binding, root in iter_binding_references(node.config, "config"):
            if root in ("input", "$input"):
                prefix = re.search(r"\$?input\.([A-Za-z_]\w*)", binding)
                if prefix and prefix[1] not in params:
                    raise ValueError(f"「{node.label}」的 {field} 引用了未公开的输入 {prefix[1]}。")
                continue
            if root in ("state", "$state", "$loop", "$tab", "$error"):
                continue
            target = ports.get(root) or nodes.get(root)
            if target is None or (target.parentId != node.parentId and target.parentId is not None and target.parentId not in ancestors):
                raise ValueError(f"「{node.label}」的 {field} 引用了作用域外变量 {root}。请将它映射到公开输入。")

    graph_edges: dict[str, list[str]] = {key: [] for key in nodes}
    targets: set[str] = set()
    for edge in graph.edges:
        source, target = nodes.get(edge.source), nodes.get(edge.target)
        if source is None or target is None:
            raise ValueError("子图连线引用了不存在的节点。")
        if source.parentId != target.parentId:
            if target.parentId == source.id and edge.sourceHandle in ("body", "try", "catch"):
                continue
            raise ValueError("子图连线跨越了容器边界。")
        handles = spec_map.get(source.type, {}).get("outputHandles", [{"id": "out"}])
        if edge.sourceHandle not in {handle["id"] for handle in handles} or edge.targetHandle != "in":
            raise ValueError("子图连线端口无效。")
        graph_edges[source.id].append(target.id)
        targets.add(target.id)

    top = {node.id for node in graph.nodes if not node.parentId}
    if top - targets != {contract.entryId} or {key for key in top if not graph_edges[key]} != {contract.exitId}:
        raise ValueError("封装子图需要一个入口和一个正常出口。")
    visited: set[str] = set()

    def check_cycle(key: str, active: set[str]) -> None:
        if key in active:
            raise ValueError("封装子图存在环形连线，请使用循环容器。")
        if key in visited:
            return
        for target in graph_edges[key]:
            check_cycle(target, active | {key})
        visited.add(key)

    for key in nodes:
        check_cycle(key, set())
    for output in contract.outputs:
        root = re.split(r"\.|\[", output.path, 1)[0]
        source = ports.get(root) or nodes.get(root)
        if root not in ("$state", "state", "$input", "input") and (source is None or source.id not in top):
            raise ValueError(f"输出「{output.name}」须来自子图顶层，容器内的数据可先写入封装的本地状态。")
        if root in ("$input", "input") and "." in output.path and re.split(r"\.|\[", output.path, 2)[1] not in params:
            raise ValueError(f"输出「{output.name}」引用了未公开的输入。")


class NodeRegistry:
    """Atomic local installs and immutable snapshots for active executions."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.packages: dict[str, NodePackage] = {}
        for path in root.glob("*.gfn"):
            try:
                package = NodePackage.decode(path.read_bytes())
                validate_package(package)
                self.packages[package.type] = package
            except (ValueError, OSError):
                continue

    @staticmethod
    def resolve(node_type: str, packages: dict[str, NodePackage], active: tuple[str, ...] = ()) -> NodePackage:
        if node_type in active or len(active) >= 16:
            raise ValueError(f"封装节点依赖成环或嵌套过深（{' → '.join((*active, node_type))}）。")
        package = packages.get(node_type)
        if not package:
            raise ValueError(f"缺少封装节点 {node_type}，请从节点库安装所需版本。")
        for dependency in package.manifest.dependencies:
            child = NodeRegistry.resolve(dependency, packages, (*active, node_type))
            if package.manifest.dependencyDigests[dependency] != child.digest:
                raise ValueError(f"封装节点 {node_type} 需要 {dependency} 的原始版本。")
        return package

    def catalog(self) -> dict[str, Any]:
        builtin = load_node_specs()
        available: set[str] = set()
        preferred: dict[str, NodePackage] = {}
        for package in self.packages.values():
            try:
                self.resolve(package.type, self.packages)
            except ValueError:
                continue
            available.add(package.type)
            current = preferred.get(package.manifest.id)
            version = lambda item: tuple(map(int, item.manifest.version.split(".")))
            if current is None or version(package) > version(current):
                preferred[package.manifest.id] = package
        return {**builtin, "nodes": builtin["nodes"] + [
            package.spec(available=package.type in available, preferred=preferred.get(package.manifest.id) is package)
            for package in sorted(self.packages.values(), key=lambda item: item.type)
        ]}

    def install(self, package: NodePackage) -> None:
        validate_package(package)
        old = self.packages.get(package.type)
        if old and old.digest != package.digest:
            raise ValueError("该节点版本已经存在，修改内容后请提高版本号。")
        self.resolve(package.type, {**self.packages, package.type: package})
        data = package.encode()
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, delete=False) as target:
            temp = Path(target.name)
            target.write(data)
        try:
            os.replace(temp, self.root / f"{package.type}.gfn")
        finally:
            temp.unlink(missing_ok=True)
        self.packages = {**self.packages, package.type: package}

    def remove(self, node_type: str) -> None:
        package = self.packages.get(node_type)
        if not package:
            raise ValueError("此节点版本已移除。")
        (self.root / f"{package.type}.gfn").unlink(missing_ok=True)
        self.packages = {key: item for key, item in self.packages.items() if key != node_type}
