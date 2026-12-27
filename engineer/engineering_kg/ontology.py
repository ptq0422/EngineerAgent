"""Versioned, explicit assembly exchange schema. No inferred mates."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Key = Annotated[str, Field(min_length=1, max_length=160, pattern=r"\S")]


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: Key
    name: Key


class Definition(Entity):
    kind: Literal["assembly", "part"]
    revision: Key
    features: dict[Key, Key] = Field(default_factory=dict)


class Occurrence(Entity):
    definition: Key
    parent: Key | None = None


class Port(BaseModel):
    model_config = ConfigDict(extra="forbid")
    occurrence: Key
    feature: Key


class Interface(Entity):
    a: Port
    b: Port
    relation: Literal[
        "concentric",
        "coincident",
        "parallel",
        "contact",
        "fixed",
        "revolute",
        "prismatic",
    ]


class Assembly(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["engineering-assembly/1"]
    definitions: list[Definition]
    occurrences: list[Occurrence]
    interfaces: list[Interface] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_structure(self):
        definitions = {d.id: d for d in self.definitions}
        instances = {o.id: o for o in self.occurrences}
        entities = self.definitions + self.occurrences + self.interfaces
        if len({e.id for e in entities}) != len(entities):
            raise ValueError("对象标识重复")
        roots = [o for o in self.occurrences if o.parent is None]
        if len(roots) != 1:
            raise ValueError("需要唯一根装配体")
        owners = {roots[0].id}
        for o in self.occurrences:
            if o.definition not in definitions:
                raise ValueError("零件定义不存在")
            if o.parent is not None:
                owners.add(o.parent)
        for owner in owners:
            if (
                owner not in instances
                or definitions[instances[owner].definition].kind != "assembly"
            ):
                raise ValueError("父节点必须是装配实例")
        checked = set()
        for o in self.occurrences:
            chain = set()
            while o.id not in checked:
                if o.id in chain:
                    raise ValueError("装配层级存在环")
                chain.add(o.id)
                if o.parent is None:
                    break
                o = instances[o.parent]
            checked.update(chain)
        for link in self.interfaces:
            if link.a.occurrence == link.b.occurrence:
                raise ValueError("接口应连接不同实例")
            for port in (link.a, link.b):
                target = instances.get(port.occurrence)
                if (
                    not target
                    or port.feature not in definitions[target.definition].features
                ):
                    raise ValueError("接口未绑定有效实例特征")
        return self

    def records(self):
        for group in ("definitions", "occurrences", "interfaces"):
            for index, obj in enumerate(getattr(self, group)):
                yield f"/{group}/{index}", "bom", obj.model_dump_json(), 0, None
