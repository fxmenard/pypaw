"""Find and rewrite TM1 instance (database) names inside Workspace asset JSON.

A book, dashboard or view references the TM1 databases it reads from somewhere in
its JSON specification. These helpers walk the whole document, so they work without
knowing the (undocumented) layout of each asset type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, Iterator, List, Tuple, Union

JsonPath = Tuple[Union[str, int], ...]


@dataclass(frozen=True)
class Reference:
    """One string in the asset JSON that mentions an instance name."""

    path: JsonPath
    value: str
    instance: str

    @property
    def path_str(self) -> str:
        out = "$"
        for part in self.path:
            out += f"[{part}]" if isinstance(part, int) else f".{part}"
        return out


def walk_strings(obj: Any, path: JsonPath = ()) -> Iterator[Tuple[JsonPath, str]]:
    """Yield ``(path, value)`` for every string value (and dict key) in a JSON document."""
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield path + (f"<key:{key}>",), key
            yield from walk_strings(value, path + (key,))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from walk_strings(value, path + (i,))


@lru_cache(maxsize=1024)
def _name_pattern(name: str) -> "re.Pattern[str]":
    # an instance name as a whole token: not glued to other letters, digits or underscores
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", re.IGNORECASE)


def find_instance_references(spec: Any, instances: Iterable[str]) -> List[Reference]:
    """Every string in ``spec`` that mentions one of ``instances`` (case-insensitive, whole token)."""
    patterns = [(name, _name_pattern(name)) for name in sorted(set(instances), key=len, reverse=True) if name]
    found = []
    for path, value in walk_strings(spec):
        for name, pattern in patterns:
            if pattern.search(value):
                found.append(Reference(path, value, name))
                break
    return found


def rewrite_strings(obj: Any, func: Callable[[str], str], rewrite_keys: bool = True) -> Any:
    """A copy of ``obj`` where every string value (and, optionally, dict key) went through ``func``."""
    if isinstance(obj, str):
        return func(obj)
    if isinstance(obj, dict):
        return {(func(k) if rewrite_keys else k): rewrite_strings(v, func, rewrite_keys) for k, v in obj.items()}
    if isinstance(obj, list):
        return [rewrite_strings(v, func, rewrite_keys) for v in obj]
    return obj


# location analysis ------------------------------------------------------------------
#: key names that usually hold a TM1 instance (database) name in asset JSON
SERVER_KEY = re.compile(r"server|database|datasource|instance|^db$|dbname", re.IGNORECASE)
_GENERATED_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"  # UUID
    r"|(?=[0-9a-f]*[0-9])[0-9a-f]{8,}(?:_[0-9a-f]+)*",  # long hex run, e.g. 0000019a2b3c4d5e_00000000
    re.IGNORECASE,
)


def fold_path(path: JsonPath) -> str:
    """A location pattern for ``path``: list indexes become ``[*]``, generated ids ``<id>``.

    ``("tm1", "sync", "values", "sheet_model0000019a2b3c4d5e_00000000", 0, "serverName")``
    folds to ``$.tm1.sync.values.sheet_model<id>[*].serverName``.
    """
    out = "$"
    for part in path:
        if isinstance(part, int):
            out += "[*]"
        else:
            out += "." + _GENERATED_ID.sub("<id>", part)
    return out


def server_like_values(obj: Any, path: JsonPath = ()) -> Iterator[Tuple[JsonPath, str]]:
    """Yield ``(path, value)`` for string values under keys that look like a server reference."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str) and SERVER_KEY.search(str(key)):
                yield path + (key,), value
            yield from server_like_values(value, path + (key,))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from server_like_values(value, path + (i,))


# environment remapping ----------------------------------------------------------------
@dataclass(frozen=True)
class InstanceNaming:
    """Instance naming convention: one base name plus a suffix per environment.

    ``InstanceNaming({"UAT": "UAT", "DEV": "DEV", "QAL": "QAL", "PROD": ""})`` reads
    ``SALESDEV`` as base ``SALES`` in ``DEV`` and renames it ``SALESQAL`` for ``QAL``
    or ``SALES`` for ``PROD``. ``exceptions`` maps a full name to a dict
    ``{environment: name}`` for instances that do not follow the convention.
    """

    suffixes: Dict[str, str]
    exceptions: Dict[str, Dict[str, str]] = field(default_factory=dict)

    def split(self, name: str) -> Tuple[str, str]:
        """``(base, environment)`` of an instance name; no known suffix means the empty-suffix environment."""
        upper = name.upper()
        for env, suffix in sorted(self.suffixes.items(), key=lambda kv: -len(kv[1])):
            if suffix and upper.endswith(suffix.upper()) and len(name) > len(suffix):
                return name[: -len(suffix)], env
        bare = [env for env, suffix in self.suffixes.items() if not suffix]
        return name, (bare[0] if bare else "")

    def renamer(self, target_env: str) -> Callable[[str], str]:
        """``rename`` bound to ``target_env``, ready for ``paw.packages.plan(rename=...)``."""
        if target_env not in self.suffixes:
            raise ValueError(f"unknown environment {target_env!r}; known: {sorted(self.suffixes)}")
        return lambda name: self.rename(name, target_env)

    def rename(self, name: str, target_env: str) -> str:
        if target_env not in self.suffixes:
            raise ValueError(f"unknown environment {target_env!r}; known: {sorted(self.suffixes)}")
        for original, per_env in self.exceptions.items():
            if name.lower() == original.lower() or name in per_env.values():
                return per_env.get(target_env, name)
        base, _ = self.split(name)
        return base + self.suffixes[target_env]


#: keys whose whole string value is a TM1 instance name (from scans of production assets)
SERVER_VALUE_KEYS = frozenset(
    k.lower()
    for k in (
        "server",
        "serverName",
        "selectedDatabase",
        "tm1viewServer",
        "tm1websheetServer",
        "tiServerSelected",
    )
)
_HREF_SERVER = re.compile(r"(Servers\(')((?:[^']|'')*)('\))")


_COLLECTIONS = ("databases", "servers")


def _server_index(items: list):
    """Index of the instance in a path list such as ``["databases", "SALES", "cubes", "Revenue"]``.

    The instance is the item right after ``databases`` (or ``servers``); a list without
    that marker has no recognised instance position and is left alone.
    """
    for i, item in enumerate(items[:-1]):
        if isinstance(item, str) and item.lower() in _COLLECTIONS and isinstance(items[i + 1], str):
            return i + 1
    return None


@dataclass(frozen=True)
class Change:
    """One planned rewrite: ``old``/``new`` are the whole strings, ``*_instance`` the names."""

    path: JsonPath
    old: str
    new: str
    old_instance: str = ""
    new_instance: str = ""

    @property
    def path_str(self) -> str:
        return Reference(self.path, self.old, "").path_str


def remap_instances(
    spec: Any, rename: Callable[[str], str], known: Iterable[str] = ()
) -> Tuple[Any, List[Change], List[Reference]]:
    """Rewrite TM1 instance references in an asset's JSON, following conservative rules.

    Only these are changed: the whole value of a server key (``server``, ``serverName``,
    ``selectedDatabase``, ...), the ``Servers('...')`` segment of an ``href``, and the
    item after ``databases`` in a ``path`` list. Cube fields, titles, names, folder paths and
    anything else are left alone, even when they equal an instance name.

    ``rename`` gets an instance name and returns the new one (or the same).
    Returns ``(new_spec, changes, warnings)``; ``warnings`` lists strings outside those
    rules that mention one of ``known``, for review. ``spec`` is not modified.
    """
    changes: List[Change] = []
    touched = set()

    def visit(obj: Any, path: JsonPath) -> Any:
        if isinstance(obj, dict):
            out = {}
            for key, value in obj.items():
                sub = path + (key,)
                lower = str(key).lower()
                if isinstance(value, str) and lower in SERVER_VALUE_KEYS and value:
                    new = rename(value)
                    if new != value:
                        changes.append(Change(sub, value, new, value, new))
                    touched.add(sub)
                    out[key] = new
                elif isinstance(value, str) and lower == "href":
                    renamed: List[Tuple[str, str]] = []

                    def swap(m, renamed=renamed):
                        renamed.append((m.group(2), rename(m.group(2))))
                        return m.group(1) + renamed[-1][1] + m.group(3)

                    new = _HREF_SERVER.sub(swap, value)
                    if new != value:
                        old_name, new_name = next((o, n) for o, n in renamed if o != n)
                        changes.append(Change(sub, value, new, old_name, new_name))
                    touched.add(sub)
                    out[key] = new
                elif lower == "path" and isinstance(value, list) and _server_index(value) is not None:
                    i = _server_index(value)
                    items = [visit(v, sub + (j,)) for j, v in enumerate(value)]
                    new = rename(value[i])
                    if new != value[i]:
                        changes.append(Change(sub + (i,), value[i], new, value[i], new))
                    touched.add(sub + (i,))
                    items[i] = new
                    out[key] = items
                else:
                    out[key] = visit(value, sub)
            return out
        if isinstance(obj, list):
            return [visit(v, path + (i,)) for i, v in enumerate(obj)]
        return obj

    new_spec = visit(spec, ())
    warnings = [r for r in find_instance_references(spec, known) if r.path not in touched] if known else []
    return new_spec, changes, warnings
