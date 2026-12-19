r"""Signature, type-hint, docstring, and `@dataclass` inspection helpers (`DocstringParser`, `DocstringSpec`, `CompiledSpecs`, `DataclassTree`)."""

import annotationlib
import dataclasses
import inspect
import re
import textwrap
import types
from abc import ABC
from annotationlib import Format, ForwardRef
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from inspect import Parameter, Signature
from typing import Any, ClassVar

from clio.arg import Arg, ParameterSpec


@dataclass(frozen=True, slots=True)
class DataclassTree:
    r"""Blueprint describing how a `@dataclass` parameter maps to flattened command-line flags.

    When a command accepts a `@dataclass` (including nested `@dataclass` fields), `clio`
    turns its fields into individual CLI flags and stores the mapping in a `DataclassTree`
    so the original dataclass objects can be rebuilt at run time.

    Attributes:
        param_name (str): Parameter or field name on the target callable or parent dataclass
            (`""` when this tree describes the root dataclass itself).
        dc_cls (type[Any]): Target `@dataclass` class to construct when the command runs.
        field_map (tuple[tuple[str, str], ...]): Pairs of `(dataclass_field, cli_param_name)`
            for direct fields on `dc_cls`.
        nested (tuple[DataclassTree, ...]): Child trees for nested `@dataclass` fields.
        required_fields (tuple[tuple[str, str], ...]): Pairs of `(dataclass_field, cli_flag)`
            for fields that have no default and must be supplied whenever this dataclass is active.
        optional_none (bool): Whether the parameter accepts `None` and defaults to `None`, so
            the dataclass is only constructed if at least one of its flags is provided.
        is_positional_only (bool): Whether the parameter is positional-only in the callable signature.
        default_instance (Any): Default `@dataclass` instance to copy and update when provided.

    Examples:
        ```python
        from dataclasses import dataclass
        from clio.docstr import DocstringParser


        @dataclass
        class Server:
            host: str = "localhost"
            port: int = 8080


        specs, tree = DocstringParser.compile_dataclass(Server)
        print(tree.field_map)
        ```
    """

    param_name: str
    dc_cls: type[Any]
    field_map: tuple[tuple[str, str], ...] = ()
    nested: tuple[DataclassTree, ...] = ()
    required_fields: tuple[tuple[str, str], ...] = ()
    optional_none: bool = False
    is_positional_only: bool = False
    default_instance: Any = None


@dataclass(frozen=True, slots=True)
class CompiledSpecs:
    r"""Complete compiled parameter metadata and unpacked `@dataclass` plans for a callable.

    Attributes:
        specs (tuple[ParameterSpec, ...]): Final ordered CLI parameter specifications after
            flattening nested dataclasses and resolving any flag name collisions.
        pos_params (tuple[str, ...]): Positional-only parameter names in declaration order.
        kw_params (tuple[str, ...]): Regular positional-or-keyword and keyword-only parameter names.
        dc_trees (tuple[DataclassTree, ...]): Unpacked trees for `@dataclass` parameters passed
            into the callable.
        self_dc_tree (DataclassTree | None): Root `@dataclass` tree when inspecting a callable
            `@dataclass` class or a method on a `@dataclass`.
        init_only_names (frozenset[str]): CLI parameter names that only populate the class
            constructor rather than being forwarded to the method body.
        skip_init_fields (frozenset[str]): Defaulted constructor fields overridden by a required
            method parameter of the same name.
        has_var_kw (bool): Whether the callable accepts arbitrary `**kwargs`.
        is_async (bool): Whether the callable is an `async def` coroutine function.

    Examples:
        ```python
        from clio.docstr import DocstringParser


        def resize(width: int, height: int = 100) -> tuple[int, int]:
            return (width, height)


        compiled = DocstringParser.compile_callable(resize)
        print([spec.flag_name for spec in compiled.specs])
        ```
    """

    specs: tuple[ParameterSpec, ...] = ()
    pos_params: tuple[str, ...] = ()
    kw_params: tuple[str, ...] = ()
    dc_trees: tuple[DataclassTree, ...] = ()
    self_dc_tree: DataclassTree | None = None
    init_only_names: frozenset[str] = frozenset()
    skip_init_fields: frozenset[str] = frozenset()
    has_var_kw: bool = False
    is_async: bool = False


@dataclass(slots=True)
class _PendingLeaf:
    r"""Internal mutable parameter candidate used during command-wide disambiguation."""

    base_spec: ParameterSpec
    field_name: str
    is_unpacked: bool
    path_segments: tuple[str, ...]
    explicit_segments: tuple[str, ...]
    originally_required: bool
    source: str = "call"
    final_name: str = ""
    final_spec: ParameterSpec | None = None


@dataclass(slots=True)
class _PendingDcNode:
    r"""Internal mutable dataclass tree node assembled before command-wide disambiguation."""

    param_name: str
    dc_cls: type[Any]
    direct_leaves: list[_PendingLeaf] = field(default_factory=list)
    children: list[_PendingDcNode] = field(default_factory=list)
    optional_none: bool = False
    is_positional_only: bool = False
    default_instance: Any = None


@dataclass(frozen=True, slots=True)
class DocstringSpec:
    r"""Cached summary of a class or function's docstring text, prose sections, and parameter definitions.

    Attributes:
        description (str): Full introductory description with structured docstring sections removed.
        help_text (str): Short first-line summary shown in subcommand overview tables.
        parameters (Mapping[str, str]): Read-only map from parameter names to their help text.
        specs (tuple[ParameterSpec, ...]): Ordered tuple of CLI parameter specifications.
        sections (Mapping[str, str]): Read-only map of parsed prose sections (`"notes"`, `"tips"`,
            `"important"`, `"warnings"`, `"examples"`, `"see_also"`, `"references"`).

    Examples:
        ```python
        from clio.docstr import DocstringParser


        def compress(path: str, level: int = 6) -> None:
            '''Compress a file to gzip format.'''


        info = DocstringParser.inspect(compress)
        print(info.help_text)
        print([spec.flag_name for spec in info.specs])
        ```
    """

    description: str = ""
    help_text: str = ""
    parameters: Mapping[str, str] = field(default_factory=dict)
    specs: tuple[ParameterSpec, ...] = ()
    sections: Mapping[str, str] = field(default_factory=dict)

    @property
    def examples(self) -> str:
        r"""Extracted `Examples:` section body, or `""` if none was defined."""
        return self.sections.get("examples", "")


class DocstringParser:
    r"""Reads Python signatures, type hints, Google/NumPy docstrings, and `@dataclass` fields.

    Results are cached at the class level so repeated lookups for the same command or function
    do not re-parse docstrings or re-evaluate type hints. Supports deferred annotations, forward
    references, `Annotated[T, Arg(...)]` metadata, and recursive `@dataclass` flag unpacking.

    Examples:
        ```python
        from clio.docstr import DocstringParser


        def greet(name: str, loud: bool = False) -> str:
            '''Say hello to someone.'''
            msg = f"Hello, {name}!"
            return msg.upper() if loud else msg


        spec = DocstringParser.inspect(greet)
        print(spec.help_text)
        print([p.flag_name for p in spec.specs])
        ```
    """

    _CACHE: ClassVar[dict[Any, dict[str, str]]] = {}
    _DESC_CACHE: ClassVar[dict[Any, tuple[str, str]]] = {}
    _SECTION_CACHE: ClassVar[dict[Any, dict[str, str]]] = {}
    _SPEC_CACHE: ClassVar[dict[Any, tuple[ParameterSpec, ...]]] = {}
    _DOC_SPEC_CACHE: ClassVar[dict[Any, DocstringSpec]] = {}
    _SIG_CACHE: ClassVar[dict[Any, tuple[Signature, dict[str, Any]]]] = {}

    _PROSE_SECTION_MAP: ClassVar[Mapping[str, str]] = {
        "note": "notes",
        "notes": "notes",
        "tip": "tips",
        "tips": "tips",
        "important": "important",
        "warning": "warnings",
        "warnings": "warnings",
        "caution": "warnings",
        "example": "examples",
        "examples": "examples",
        "see also": "see_also",
        "see_also": "see_also",
        "reference": "references",
        "references": "references",
    }
    _ALL_SECTION_HEADERS: ClassVar[frozenset[str]] = frozenset(
        "args arguments parameters returns yields raises attributes".split()
    ) | {"keyword args", "keyword arguments", *_PROSE_SECTION_MAP}
    _FENCE_OPEN_RE: ClassVar[re.Pattern[str]] = re.compile(r"^(`{3,}|~{3,})[^`~]*$")
    _SECTION_SPLIT_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:^|\n)[ \t]*(?:"
        r"(?:Args|Arguments|Parameters|Keyword Args|Keyword Arguments|Returns|Yields|Raises|Attributes|Note|Notes|Tip|Tips|Important|Caution|Example|Examples|See Also|Reference|References|Warning|Warnings):[ \t]*(?:\n|$)"
        r"|"
        r"(?:Parameters|Returns|Yields|Raises|Attributes|See Also|Note|Notes|Tip|Tips|Important|Caution|Reference|References|Example|Examples|Warning|Warnings)[ \t]*\n[ \t]*-+(?:\n|$)"
        r")",
        re.DOTALL,
    )
    _NUMPY_SECTION_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:Parameters|Attributes)\s*\n\s*-+\s*\n(?P<content>.*?)(?=\n\s*(?:Parameters|Returns|Yields|Attributes|Raises|See Also|Note|Notes|Tip|Tips|Important|Caution|Reference|References|Example|Examples|Warning|Warnings)\s*\n\s*-+|$)",
        re.DOTALL,
    )
    _NUMPY_ITEM_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?P<name>\w+)\s*(?::\s*(?P<type>[^\n]+))?\n(?P<desc>(?:[ \t]+[^\n]*\n?)+)",
        re.MULTILINE,
    )
    _GOOGLE_SECTION_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:Args|Arguments|Parameters|Keyword Args|Keyword Arguments|Attributes):\s*\n(?P<content>.*?)(?=\n\s*(?:Args|Arguments|Parameters|Keyword Args|Keyword Arguments|Returns|Yields|Raises|Attributes|Note|Notes|Tip|Tips|Important|Caution|Example|Examples|See Also|Reference|References|Warning|Warnings):\s*\n|$)",
        re.DOTALL,
    )
    _GOOGLE_ITEM_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?P<indent>[ \t]+)(?P<name>\*{0,2}\w+)(?:\s*\([^\n:]*\))?:\s*(?P<first_line>[^\n]*)(?P<cont>(?:\n(?P=indent)[ \t]+[^\n]*)*)",
        re.MULTILINE,
    )

    @classmethod
    def clear_cache(cls) -> None:
        r"""Clear all cached docstrings, sections, signatures, and compiled parameter specifications."""
        for cache in (
            cls._CACHE,
            cls._DESC_CACHE,
            cls._SECTION_CACHE,
            cls._SPEC_CACHE,
            cls._DOC_SPEC_CACHE,
            cls._SIG_CACHE,
        ):
            cache.clear()

    @classmethod
    def normalize_section_key(cls, name: str) -> str | None:
        r"""Normalize a Google/NumPy section heading into a canonical section key.

        Args:
            name (str): Raw heading name (such as `"Example"`, `"Notes"`, `"Caution"`, or `"See Also"`).

        Returns:
            str | None: Canonical key (`"notes"`, `"tips"`, `"important"`, `"warnings"`,
                `"examples"`, `"see_also"`, `"references"`), or `None` if unrecognized.
        """
        cleaned = name.strip().rstrip(":").lower().replace("-", " ")
        return cls._PROSE_SECTION_MAP.get(cleaned)

    @staticmethod
    def normalize_examples(examples: str | Sequence[str] | None) -> str:
        r"""Normalize `examples` input into clean Markdown text.

        Strings are dedented and treated as Markdown (preserving fenced code blocks and prose);
        a sequence of shell command strings is joined and wrapped in a ```` ```bash ```` block.

        Args:
            examples (str | Sequence[str] | None): Raw Markdown string, list of CLI commands, or `None`.

        Returns:
            str: Clean Markdown text, or `""` when empty.
        """
        if examples is None:
            return ""
        if isinstance(examples, str):
            return inspect.cleandoc(examples).strip()
        lines = [str(line).rstrip() for line in examples if str(line).strip()]
        if not lines:
            return ""
        return "```bash\n" + "\n".join(lines) + "\n```"

    @classmethod
    def merge_sections(
        cls,
        base: Mapping[str, str] | None = None,
        *,
        overrides: Mapping[str, str] | None = None,
        examples: str | Sequence[str] | None = None,
    ) -> Mapping[str, str]:
        r"""Combine base docstring sections with explicit `sections` and `examples` overrides.

        Setting an override to `""` (or `examples=""` / `examples=()`) removes that section
        from the merged result.

        Args:
            base (Mapping[str, str] | None): Base sections extracted from docstrings.
            overrides (Mapping[str, str] | None): Explicit per-section overrides.
            examples (str | Sequence[str] | None): Explicit `examples` string or command sequence override.

        Returns:
            Mapping[str, str]: Read-only mapping of canonical section keys to Markdown bodies.
        """
        merged: dict[str, str] = {}
        for mapping in (base, overrides):
            for raw_key, raw_val in (mapping or {}).items():
                key = cls.normalize_section_key(raw_key) or raw_key.strip().lower()
                if val := inspect.cleandoc(raw_val).strip():
                    merged[key] = val
                else:
                    merged.pop(key, None)
        if examples is not None:
            if norm_ex := cls.normalize_examples(examples):
                merged["examples"] = norm_ex
            else:
                merged.pop("examples", None)
        return types.MappingProxyType(merged)

    @classmethod
    def _extract_doc_sections(cls, doc: str) -> dict[str, str]:
        r"""Parse all Google/NumPy prose sections from a single cleaned docstring."""
        lines = doc.splitlines()
        found: dict[str, list[str]] = {}
        current_key: str | None = None
        current_lines: list[str] = []
        fence_char, fence_len, idx, total = "", 0, 0, len(lines)

        while idx < total:
            line = lines[idx]
            stripped = line.lstrip()
            if fence_char:
                if current_key is not None:
                    current_lines.append(line)
                close_cand = stripped.rstrip()
                if close_cand and len(close_cand) >= fence_len and set(close_cand) == {fence_char}:
                    fence_char, fence_len = "", 0
                idx += 1
                continue

            next_header: str | None = None
            step = 1
            if line == stripped:
                rstripped = line.rstrip()
                if rstripped.endswith(":") and (cand := rstripped[:-1].strip().lower()) in cls._ALL_SECTION_HEADERS:
                    next_header = cand
                elif idx + 1 < total and (cand := rstripped.lower()) in cls._ALL_SECTION_HEADERS:
                    underline = lines[idx + 1].strip()
                    if len(underline) >= 3 and set(underline) == {"-"}:
                        next_header, step = cand, 2

            if next_header is not None:
                if current_key is not None and (body := textwrap.dedent("\n".join(current_lines)).strip()):
                    found.setdefault(current_key, []).append(body)
                current_key, current_lines = cls._PROSE_SECTION_MAP.get(next_header), []
                idx += step
                continue

            if current_key is not None:
                current_lines.append(line)
            if (fence_match := cls._FENCE_OPEN_RE.match(stripped)) is not None:
                token = fence_match.group(1)
                fence_char, fence_len = token[0], len(token)
            idx += 1

        if current_key is not None and (body := textwrap.dedent("\n".join(current_lines)).strip()):
            found.setdefault(current_key, []).append(body)
        return {k: "\n\n".join(parts) for k, parts in found.items()}

    @classmethod
    def parse_sections(cls, target: Any) -> dict[str, str]:
        r"""Extract and cache Google/NumPy prose sections from a class, module, or callable.

        Recognizes `Notes`, `Tips`, `Important`, `Warnings`/`Caution`, `Examples`, `See Also`,
        and `References` while ignoring lines inside fenced code blocks. For classes, sections
        in the class docstring take precedence and fall back to `__init__`, `__call__`, or
        parent classes for any omitted sections.

        Args:
            target (Any): Class, module, or callable whose docstrings should be parsed.

        Returns:
            dict[str, str]: Mapping from canonical section keys to dedented Markdown bodies.

        Examples:
            ```python
            from clio.docstr import DocstringParser


            def run_job() -> None:
                '''Run a batch job.'''


            run_job.__doc__ = "Run a batch job.\n\nNotes:\n    Safe to re-run.\n"
            assert DocstringParser.parse_sections(run_job)["notes"] == "Safe to re-run."
            ```
        """
        key = cls._cache_key(target)
        if key is not None and (cached := cls._SECTION_CACHE.get(key)) is not None:
            return dict(cached)

        sections: dict[str, str] = {}
        for doc in cls._iter_docstrings(target):
            for sec_key, body in cls._extract_doc_sections(doc).items():
                sections.setdefault(sec_key, body)

        if key is not None:
            cls._SECTION_CACHE[key] = sections
        return dict(sections)

    _IGNORED_BASES: ClassVar[frozenset[str]] = frozenset(
        "BaseCommand Command CommandGroup DataclassCommand FunctionCommand BoundMethodCommand".split()
    )

    @classmethod
    def _is_ignored_base(cls, base: type[Any]) -> bool:
        r"""Check whether a base class in MRO should be ignored during docstring resolution."""
        return base in (object, ABC) or (base.__name__ in cls._IGNORED_BASES and base.__module__.startswith("clio"))

    @staticmethod
    def _eval_owner(target: Any, owner: Any = None, fallback: Any = None) -> Any:
        r"""Resolve the evaluation namespace owner for forward-reference evaluation."""
        if owner is not None:
            return owner
        if isinstance(target, type):
            return target
        if inspect.ismethod(target):
            return target.__self__ if isinstance(target.__self__, type) else type(target.__self__)
        return target if fallback is None else fallback

    @staticmethod
    def _is_clio_command_cls(target: type[Any]) -> bool:
        r"""Return `True` when `target` inherits from `clio`'s `BaseCommand` hierarchy."""
        return any(b.__name__ in ("BaseCommand", "Command") and b.__module__.startswith("clio") for b in target.__mro__)

    @staticmethod
    def _cache_key(target: Any) -> Any:
        r"""Compute a hashable cache key for a target class, method, or callable."""
        if inspect.ismethod(target):
            return (target.__self__ if isinstance(target.__self__, type) else type(target.__self__), target.__func__)
        try:
            hash(target)
        except TypeError:
            return None
        return target

    @classmethod
    def resolve_annotations(
        cls,
        target: Any,
        *,
        owner: type[Any] | None = None,
    ) -> dict[str, Any]:
        r"""Read and evaluate type annotations on a function, method, or class safely.

        Unresolved forward references are preserved rather than raising `NameError`, so
        commands with stringified or circular type hints can still be inspected cleanly.

        Args:
            target (Any): Function, method, or class whose type hints should be read.
            owner (type[Any] | None): Enclosing class used when resolving forward references.

        Returns:
            dict[str, Any]: Map of parameter or attribute names to resolved types (or forward references).
        """
        raw_fn = target.__func__ if inspect.ismethod(target) else target
        fn = raw_fn if isinstance(raw_fn, type) else inspect.unwrap(raw_fn)
        eval_owner = cls._eval_owner(target, owner, fn)

        try:
            raw_hints = annotationlib.get_annotations(fn, format=Format.FORWARDREF)
            if any(isinstance(v, str) for v in raw_hints.values()):
                raw_hints = annotationlib.get_annotations(fn, format=Format.FORWARDREF, eval_str=True)
        except Exception:
            return {}

        resolved: dict[str, Any] = {}
        for key, val in raw_hints.items():
            resolved[key] = (
                ParameterSpec.eval_forward_ref(val, owner=eval_owner) if isinstance(val, ForwardRef) else val
            )
        return resolved

    @classmethod
    def inspect_callable(
        cls,
        callable_obj: Callable[..., Any],
        *,
        owner: Any = None,
    ) -> tuple[Signature, dict[str, Any]]:
        r"""Inspect and cache a callable's signature and resolved type hints in one pass.

        Args:
            callable_obj (Callable[..., Any]): Function or method to inspect.
            owner (Any): Optional enclosing class context for resolving forward references.

        Returns:
            tuple[Signature, dict[str, Any]]: A `(signature, type_hints)` tuple.
        """
        raw_fn = callable_obj.__func__ if inspect.ismethod(callable_obj) else callable_obj
        fn = inspect.unwrap(raw_fn)
        eval_owner = cls._eval_owner(callable_obj, owner, fn)
        cache_key = (eval_owner, fn)
        if (cached := cls._SIG_CACHE.get(cache_key)) is not None:
            return cached

        sig = inspect.signature(fn, annotation_format=Format.FORWARDREF)
        if any(isinstance(p.annotation, str) for p in sig.parameters.values()):
            try:
                sig = inspect.signature(fn, annotation_format=Format.FORWARDREF, eval_str=True)
            except Exception:
                pass

        hints: dict[str, Any] = {}
        for name, param in sig.parameters.items():
            ann = param.annotation
            if ann is Parameter.empty:
                continue
            hints[name] = ParameterSpec.eval_forward_ref(ann, owner=eval_owner) if isinstance(ann, ForwardRef) else ann

        result = (sig, hints)
        cls._SIG_CACHE[cache_key] = result
        return result

    @classmethod
    def _iter_docstrings(cls, target: Any) -> list[str]:
        r"""Collect cleaned docstrings in priority order from a class MRO, module, or callable."""
        docs: list[str] = []

        if isinstance(target, type):
            classes_to_search = [b for b in target.__mro__ if not cls._is_ignored_base(b)]
        elif isinstance(target, types.ModuleType):
            if mod_doc := inspect.getdoc(target):
                docs.append(mod_doc)
            classes_to_search = []
        elif inspect.ismethod(target):
            owner = target.__self__ if isinstance(target.__self__, type) else type(target.__self__)
            if own_doc := inspect.getdoc(inspect.unwrap(target)):
                if not cls._is_ignored_base(owner) or target.__name__ not in ("__init__", "__call__"):
                    docs.append(own_doc)
            classes_to_search = [b for b in owner.__mro__ if not cls._is_ignored_base(b)]
        elif inspect.isfunction(target):
            if own_doc := inspect.getdoc(inspect.unwrap(target)):
                docs.append(own_doc)
            classes_to_search = []
        else:
            if "__call__" in type(target).__dict__:
                if call_doc := inspect.getdoc(inspect.unwrap(type(target).__dict__["__call__"])):
                    docs.append(call_doc)
            classes_to_search = [b for b in type(target).__mro__ if not cls._is_ignored_base(b)]

        for base in classes_to_search:
            raw_cls_doc = base.__dict__.get("__doc__")
            if isinstance(raw_cls_doc, str) and raw_cls_doc.strip():
                docs.append(inspect.cleandoc(raw_cls_doc))
            for method_name in ("__init__", "__call__"):
                if method_name in base.__dict__:
                    if method_doc := inspect.getdoc(inspect.unwrap(base.__dict__[method_name])):
                        docs.append(method_doc)

        return docs

    @classmethod
    def parse_description(cls, target: Any) -> tuple[str, str]:
        r"""Extract and cache the description body and one-line summary from a docstring.

        Strips structured sections (`Args:`, `Parameters:`, `Returns:`, `Examples:`, etc.)
        so help text stays clean and readable.

        Args:
            target (Any): Class, module, or callable whose docstring should be read.

        Returns:
            tuple[str, str]: A `(description, help_text)` pair where `help_text` is the first line.
        """
        key = cls._cache_key(target)
        if key is not None and (cached := cls._DESC_CACHE.get(key)) is not None:
            return cached

        result = ("", "")
        for doc in cls._iter_docstrings(target):
            cleaned = cls._SECTION_SPLIT_RE.split(doc, maxsplit=1)[0].strip()
            if cleaned:
                first_line = cleaned.splitlines()[0].strip()
                result = (cleaned, first_line)
                break

        if key is not None:
            cls._DESC_CACHE[key] = result
        return result

    @classmethod
    def parse_parameters(cls, target_cls: type[Any] | Callable[..., Any]) -> dict[str, str]:
        r"""Extract and cache per-parameter help text from Google- or NumPy-style docstrings.

        Searches the target's docstring (and parent classes for subclasses) for `Args:`,
        `Parameters:`, and `Attributes:` entries.

        Args:
            target_cls (type[Any] | Callable[..., Any]): Class or callable to inspect.

        Returns:
            dict[str, str]: Map of parameter names to cleaned help descriptions.

        Examples:
            ```python
            from clio.docstr import DocstringParser


            def copy(src: str, dst: str) -> None:
                '''Copy a file.'''


            copy.__doc__ = "Copy a file.\n\nArgs:\n    src: Source file path.\n    dst: Destination file path.\n"
            print(DocstringParser.parse_parameters(copy))
            ```
        """
        key = cls._cache_key(target_cls)
        if key is not None and (cached := cls._CACHE.get(key)) is not None:
            return dict(cached)

        docs_to_search = cls._iter_docstrings(target_cls)
        params: dict[str, str] = {}

        for doc in docs_to_search:
            for g_match in cls._GOOGLE_SECTION_RE.finditer(doc):
                section = g_match.group("content")
                for item in cls._GOOGLE_ITEM_RE.finditer(section):
                    name = item.group("name").lstrip("*")
                    first = item.group("first_line").strip()
                    cont_lines = [line.strip() for line in (item.group("cont") or "").splitlines() if line.strip()]
                    desc = " ".join([p for p in (first, *cont_lines) if p]).strip()
                    if desc and name not in params:
                        params[name] = desc

            for n_match in cls._NUMPY_SECTION_RE.finditer(doc):
                section = n_match.group("content")
                for item in cls._NUMPY_ITEM_RE.finditer(section):
                    name = item.group("name").lstrip("*")
                    desc = " ".join(line.strip() for line in item.group("desc").splitlines() if line.strip())
                    if desc and name not in params:
                        params[name] = desc

        if key is not None:
            cls._CACHE[key] = params
        return dict(params)

    @classmethod
    def _collect_dataclass_hints(cls, dc_cls: type[Any]) -> dict[str, Any]:
        r"""Collect resolved field annotations across a `@dataclass` MRO."""
        type_hints = cls.resolve_annotations(dc_cls, owner=dc_cls)
        for base in dc_cls.__mro__[1:]:
            if dataclasses.is_dataclass(base):
                base_hints = cls.resolve_annotations(base, owner=dc_cls)
                for k, v in base_hints.items():
                    type_hints.setdefault(k, v)
        return type_hints

    @classmethod
    def is_flattenable_dataclass(
        cls,
        dc_cls: Any,
        *,
        _seen: frozenset[type[Any]] = frozenset(),
    ) -> bool:
        r"""Check whether a `@dataclass` type can be unpacked automatically into CLI flags.

        A `@dataclass` is unpackable when it has at least one CLI-supported constructor field
        and every required constructor field can be parsed from CLI arguments (a basic scalar,
        collection, custom `Arg(parser=...)`, or another unpackable `@dataclass`).

        Args:
            dc_cls (Any): Candidate type to check.
            _seen (frozenset[type[Any]]): Internal set of already-visited classes used to guard
                against recursive type cycles.

        Returns:
            bool: `True` when `dc_cls` should be flattened into CLI flags automatically.
        """
        if not isinstance(dc_cls, type) or not dataclasses.is_dataclass(dc_cls) or dc_cls in _seen:
            return False
        if cls._is_clio_command_cls(dc_cls):
            return False

        init_fields = [f for f in dataclasses.fields(dc_cls) if f.init]
        if not init_fields:
            return False

        type_hints = cls._collect_dataclass_hints(dc_cls)
        next_seen = _seen | {dc_cls}
        any_coercible = False

        for f in init_fields:
            raw_ann = type_hints.get(f.name, f.type)
            ann, _, f_meta = ParameterSpec.unwrap_annotation(raw_ann, owner=dc_cls)
            coercible = (
                (f_meta is not None and f_meta.parser is not None)
                or ParameterSpec.is_cli_coercible_annotation(raw_ann, owner=dc_cls)
                or cls.is_flattenable_dataclass(ann, _seen=next_seen)
            )
            is_req = f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
            if is_req and not coercible:
                return False
            if coercible:
                any_coercible = True

        return any_coercible

    @staticmethod
    def _normalize_flag_key(name: str) -> str:
        r"""Normalize a Python/CLI parameter identifier for collision detection."""
        return name.replace("-", "_").lower()

    @classmethod
    def _unpack_dataclass(
        cls,
        dc_cls: type[Any],
        *,
        param_name: str = "",
        path_segments: tuple[str, ...] = (),
        explicit_segments: tuple[str, ...] = (),
        inherited_group: str | None = None,
        default_instance: Any = None,
        optional_none: bool = False,
        optional_ancestors: bool = False,
        is_root_dc: bool = False,
        is_positional_only: bool = False,
        only_coercible: bool = False,
        source: str = "call",
        _seen: frozenset[type[Any]] = frozenset(),
    ) -> tuple[_PendingDcNode, list[_PendingLeaf]]:
        r"""Recursively unpack a `@dataclass` into a pending binding tree and leaf parameter candidates."""
        type_hints = cls._collect_dataclass_hints(dc_cls)
        param_docs = cls.parse_parameters(dc_cls)
        has_inst = default_instance is not None and isinstance(default_instance, dc_cls)
        node = _PendingDcNode(
            param_name=param_name,
            dc_cls=dc_cls,
            optional_none=optional_none,
            is_positional_only=is_positional_only,
            default_instance=default_instance if has_inst else None,
        )
        all_leaves: list[_PendingLeaf] = []
        next_seen = _seen | {dc_cls}

        for f in dataclasses.fields(dc_cls):
            if not f.init:
                continue

            raw_ann = type_hints.get(f.name, f.type)
            annotation, f_has_none, f_meta = ParameterSpec.unwrap_annotation(raw_ann, owner=dc_cls)
            eff_group = f_meta.group if (f_meta is not None and f_meta.group) else inherited_group

            if has_inst and hasattr(default_instance, f.name):
                f_default: Any = getattr(default_instance, f.name)
                f_has_default = True
            elif f.default is not dataclasses.MISSING:
                f_default = f.default
                f_has_default = True
            elif f.default_factory is not dataclasses.MISSING:
                f_default = f.default_factory()
                f_has_default = True
            else:
                f_default = inspect.Parameter.empty
                f_has_default = False

            if (f_meta is None or f_meta.parser is None) and cls.is_flattenable_dataclass(annotation, _seen=next_seen):
                child_default_inst = f_default if isinstance(f_default, annotation) else None
                child_optional_none = f_has_none and f_has_default and f_default is None
                child_explicit_seg = Arg.resolve_prefix(f_meta.prefix, f.name) if f_meta is not None else None
                child_path_seg = child_explicit_seg or f.name.replace("-", "_")
                child_explicit = (*explicit_segments, child_explicit_seg) if child_explicit_seg else explicit_segments
                child_node, child_leaves = cls._unpack_dataclass(
                    annotation,
                    param_name=f.name,
                    path_segments=(*path_segments, child_path_seg),
                    explicit_segments=child_explicit,
                    inherited_group=eff_group,
                    default_instance=child_default_inst,
                    optional_none=child_optional_none,
                    optional_ancestors=optional_ancestors or child_optional_none,
                    is_root_dc=False,
                    only_coercible=True,
                    source=source,
                    _seen=next_seen,
                )
                node.children.append(child_node)
                all_leaves.extend(child_leaves)
                continue

            if only_coercible:
                coercible = (f_meta is not None and f_meta.parser is not None) or (
                    ParameterSpec.is_cli_coercible_annotation(raw_ann, owner=dc_cls)
                )
                if not coercible:
                    continue

            originally_required = not f_has_default
            if optional_ancestors:
                spec_default: Any = f_default if f_has_default else None
                spec_is_optional = True
                eff_pos: bool | None = False
            elif not is_root_dc:
                spec_default = f_default
                spec_is_optional = f_has_none or f_has_default
                eff_pos = True if (f_meta is not None and f_meta.positional is True) else False
            else:
                spec_default = f_default
                spec_is_optional = f_has_none or f_has_default
                eff_pos = f_meta.positional if f_meta is not None else None

            if f_meta is not None:
                eff_meta: Arg | None = dataclasses.replace(f_meta, group=eff_group, positional=eff_pos)
            elif eff_group is not None or eff_pos is not None:
                eff_meta = Arg(group=eff_group, positional=eff_pos)
            else:
                eff_meta = None

            kind = inspect.Parameter.KEYWORD_ONLY if f.kw_only else inspect.Parameter.POSITIONAL_OR_KEYWORD
            field_help = str(f.metadata["help"]) if "help" in f.metadata else ""
            meta_help = f_meta.help if f_meta is not None else ""
            doc = field_help or meta_help or param_docs.get(f.name, "")

            leaf = _PendingLeaf(
                base_spec=ParameterSpec(
                    name=f.name,
                    annotation=annotation,
                    default=spec_default,
                    docstring=doc,
                    is_optional=spec_is_optional,
                    kind=kind,
                    arg_meta=eff_meta,
                ),
                field_name=f.name,
                is_unpacked=not is_root_dc,
                path_segments=path_segments,
                explicit_segments=explicit_segments,
                originally_required=originally_required,
                source=source,
            )
            node.direct_leaves.append(leaf)
            all_leaves.append(leaf)

        return node, all_leaves

    @classmethod
    def _extract_callable_entries(
        cls,
        callable_obj: Callable[..., Any],
        *,
        owner: Any = None,
        doc_source: Any = None,
        source: str = "call",
    ) -> tuple[list[_PendingLeaf], list[_PendingDcNode], list[str], list[str], bool, bool]:
        r"""Introspect a single callable into pending leaf candidates and parameter `@dataclass` trees."""
        unwrapped = inspect.unwrap(callable_obj)
        is_async = inspect.iscoroutinefunction(callable_obj) or inspect.iscoroutinefunction(unwrapped)
        eval_owner = cls._eval_owner(callable_obj, owner, unwrapped)

        sig, type_hints = cls.inspect_callable(callable_obj, owner=eval_owner)
        param_docs = cls.parse_parameters(callable_obj if doc_source is None else doc_source)
        entries: list[_PendingLeaf] = []
        dc_nodes: list[_PendingDcNode] = []
        pos_params: list[str] = []
        kw_params: list[str] = []
        has_var_kw = False

        for idx, param in enumerate(sig.parameters.values()):
            if idx == 0 and param.name in ("self", "cls"):
                continue
            if param.kind == inspect.Parameter.VAR_POSITIONAL:
                continue
            if param.kind == inspect.Parameter.VAR_KEYWORD:
                has_var_kw = True
                continue

            raw_ann = type_hints.get(param.name, param.annotation)
            annotation, has_none, arg_meta = ParameterSpec.unwrap_annotation(raw_ann, owner=eval_owner)

            if (arg_meta is None or arg_meta.parser is None) and cls.is_flattenable_dataclass(annotation):
                default_inst = param.default if isinstance(param.default, annotation) else None
                optional_none = has_none and param.default is None
                explicit_seg = Arg.resolve_prefix(arg_meta.prefix, param.name) if arg_meta is not None else None
                path_seg = explicit_seg or param.name.replace("-", "_")
                explicit_segs = (explicit_seg,) if explicit_seg else ()
                inherited_group = arg_meta.group if (arg_meta is not None and arg_meta.group) else None
                is_pos_only = param.kind == inspect.Parameter.POSITIONAL_ONLY
                dc_node, dc_leaves = cls._unpack_dataclass(
                    annotation,
                    param_name=param.name,
                    path_segments=(path_seg,),
                    explicit_segments=explicit_segs,
                    inherited_group=inherited_group,
                    default_instance=default_inst,
                    optional_none=optional_none,
                    optional_ancestors=optional_none,
                    is_root_dc=False,
                    is_positional_only=is_pos_only,
                    only_coercible=True,
                    source=source,
                )
                dc_nodes.append(dc_node)
                entries.extend(dc_leaves)
                if is_pos_only:
                    pos_params.append(param.name)
                continue

            has_default = param.default is not inspect.Parameter.empty
            is_optional = has_none or has_default
            doc = (arg_meta.help if arg_meta is not None and arg_meta.help else "") or param_docs.get(param.name, "")

            entries.append(
                _PendingLeaf(
                    base_spec=ParameterSpec(
                        name=param.name,
                        annotation=annotation,
                        default=param.default,
                        docstring=doc,
                        is_optional=is_optional,
                        kind=param.kind,
                        arg_meta=arg_meta,
                    ),
                    field_name=param.name,
                    is_unpacked=False,
                    path_segments=(),
                    explicit_segments=(),
                    originally_required=not has_default,
                    source=source,
                )
            )
            if param.kind == inspect.Parameter.POSITIONAL_ONLY:
                pos_params.append(param.name)
            elif param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
                kw_params.append(param.name)

        return entries, dc_nodes, pos_params, kw_params, has_var_kw, is_async

    @staticmethod
    def _order_fused_specs(
        kept_init: Sequence[_PendingLeaf],
        kept_call: Sequence[_PendingLeaf],
    ) -> tuple[ParameterSpec, ...]:
        r"""Order fused specs as call positionals, init positionals, init options, then call options."""
        return tuple(
            lf.final_spec
            for lf in (
                *(x for x in kept_call if x.final_spec is not None and x.final_spec.is_positional),
                *(x for x in kept_init if x.final_spec is not None and x.final_spec.is_positional),
                *(x for x in kept_init if x.final_spec is not None and not x.final_spec.is_positional),
                *(x for x in kept_call if x.final_spec is not None and not x.final_spec.is_positional),
            )
            if lf.final_spec is not None
        )

    @classmethod
    def _disambiguate_leaves(cls, entries: Sequence[_PendingLeaf]) -> None:
        r"""Resolve minimal per-field auto-prefixing, `Arg(env=...)` prefixing, and short-flag collisions."""
        for leaf in entries:
            if not leaf.is_unpacked or not leaf.explicit_segments:
                leaf.final_name = leaf.field_name
            else:
                leaf.final_name = "_".join((*leaf.explicit_segments, leaf.field_name))

        counts = Counter(cls._normalize_flag_key(lf.final_name) for lf in entries)
        for leaf in entries:
            if leaf.is_unpacked and counts[cls._normalize_flag_key(leaf.final_name)] > 1 and leaf.path_segments:
                leaf.final_name = "_".join((*leaf.path_segments, leaf.field_name))

        recount = Counter(cls._normalize_flag_key(lf.final_name) for lf in entries)
        used: set[str] = {cls._normalize_flag_key(lf.final_name) for lf in entries if not lf.is_unpacked}
        for leaf in entries:
            if not leaf.is_unpacked:
                continue
            key = cls._normalize_flag_key(leaf.final_name)
            if recount[key] > 1:
                candidate, suffix = leaf.final_name, 2
                while cls._normalize_flag_key(candidate) in used:
                    candidate, suffix = f"{leaf.final_name}_{suffix}", suffix + 1
                leaf.final_name = candidate
                used.add(cls._normalize_flag_key(candidate))
            else:
                used.add(key)

        flag_claims: dict[str, int] = {}
        for leaf in entries:
            probe = dataclasses.replace(leaf.base_spec, name=leaf.final_name)
            if not probe.is_positional:
                for flag in (probe.flag_name, probe.negated_flag):
                    if flag is not None:
                        flag_claims[flag] = flag_claims.get(flag, 0) + 1
            if probe.arg_meta is not None:
                for sf in probe.arg_meta.short_flags:
                    flag_claims[sf] = flag_claims.get(sf, 0) + 1

        for leaf in entries:
            orig_meta = leaf.base_spec.arg_meta
            was_prefixed = leaf.is_unpacked and (leaf.final_name != leaf.field_name)
            updated_meta: Arg | None = None
            if orig_meta is not None:
                new_short: str | Sequence[str] = (
                    tuple(sf for sf in orig_meta.short_flags if flag_claims.get(sf, 0) == 1)
                    if leaf.is_unpacked
                    else orig_meta.short
                )
                new_env = orig_meta.env
                if was_prefixed and orig_meta.env:
                    prefix_len = len(leaf.final_name) - len(leaf.field_name) - 1
                    prefix_raw = leaf.final_name[:prefix_len] if prefix_len > 0 else "_".join(leaf.path_segments)
                    prefix_upper = prefix_raw.replace("-", "_").upper()
                    if prefix_upper and not orig_meta.env.upper().startswith(f"{prefix_upper}_"):
                        new_env = f"{prefix_upper}_{orig_meta.env}"
                updated_meta = dataclasses.replace(orig_meta, short=new_short, env=new_env)
            leaf.final_spec = dataclasses.replace(leaf.base_spec, name=leaf.final_name, arg_meta=updated_meta)

    @classmethod
    def _freeze_dc_node(cls, node: _PendingDcNode) -> DataclassTree:
        r"""Convert a disambiguated `_PendingDcNode` into an immutable `DataclassTree`."""
        field_map = tuple((lf.field_name, lf.final_name) for lf in node.direct_leaves)
        required_fields = tuple(
            (lf.field_name, lf.final_spec.flag_name if lf.final_spec is not None else lf.final_name)
            for lf in node.direct_leaves
            if lf.originally_required
        )
        nested = tuple(cls._freeze_dc_node(ch) for ch in node.children)
        return DataclassTree(
            param_name=node.param_name,
            dc_cls=node.dc_cls,
            field_map=field_map,
            nested=nested,
            required_fields=required_fields,
            optional_none=node.optional_none,
            is_positional_only=node.is_positional_only,
            default_instance=node.default_instance,
        )

    @classmethod
    def _fuse_pending_entries(
        cls,
        init_leaves: Sequence[_PendingLeaf],
        call_leaves: Sequence[_PendingLeaf],
        *,
        init_direct_leaves: Sequence[_PendingLeaf] | None = None,
        call_pos_params: Sequence[str],
        call_kw_params: Sequence[str],
    ) -> tuple[
        list[_PendingLeaf],
        list[_PendingLeaf],
        tuple[str, ...],
        tuple[str, ...],
        frozenset[str],
        frozenset[str],
        dict[str, _PendingLeaf],
    ]:
        r"""Fuse constructor/self direct leaves with call direct leaves before command-wide disambiguation."""
        direct_init = list(init_leaves if init_direct_leaves is None else init_direct_leaves)
        init_direct_by_name = {lf.field_name: lf for lf in direct_init if not lf.is_unpacked}

        required_call_overrides: dict[str, _PendingLeaf] = {}
        skip_init_fields: set[str] = set()
        overlapped_init_only: set[str] = set()
        kept_call: list[_PendingLeaf] = []

        for lf in call_leaves:
            if not lf.is_unpacked and lf.field_name in init_direct_by_name:
                init_lf = init_direct_by_name[lf.field_name]
                if lf.originally_required:
                    required_call_overrides[lf.field_name] = lf
                    if not init_lf.originally_required:
                        skip_init_fields.add(lf.field_name)
                    kept_call.append(lf)
                else:
                    overlapped_init_only.add(lf.field_name)
            else:
                kept_call.append(lf)

        kept_init = [lf for lf in init_leaves if lf.is_unpacked or lf.field_name not in required_call_overrides]
        filtered_pos = tuple(p for p in call_pos_params if p not in overlapped_init_only)
        filtered_kw = tuple(k for k in call_kw_params if k not in overlapped_init_only)

        return (
            kept_init,
            kept_call,
            filtered_pos,
            filtered_kw,
            frozenset(overlapped_init_only),
            frozenset(skip_init_fields),
            required_call_overrides,
        )

    @classmethod
    def compile_dataclass(
        cls,
        dc_cls: type[Any],
        *,
        default_instance: Any = None,
        only_coercible: bool = False,
        is_root_dc: bool = True,
    ) -> tuple[tuple[ParameterSpec, ...], DataclassTree]:
        r"""Turn a `@dataclass` class into CLI parameter specifications and a reconstruction tree.

        Nested `@dataclass` fields are unpacked recursively, and any overlapping field names
        automatically receive minimal prefixes so flags stay unique.

        Args:
            dc_cls (type[Any]): Target `@dataclass` class to compile.
            default_instance (Any): Optional pre-built instance whose field values override
                class defaults.
            only_coercible (bool): Skip optional fields whose types cannot be parsed from CLI strings.
            is_root_dc (bool): Treat top-level required fields as positional arguments unless
                overridden via `Arg(positional=False)`.

        Returns:
            tuple[tuple[ParameterSpec, ...], DataclassTree]: Ordered parameter specifications and
                the matching [`DataclassTree`][clio.docstr.DataclassTree].

        Examples:
            ```python
            from dataclasses import dataclass
            from clio.docstr import DocstringParser


            @dataclass
            class BuildOpts:
                target: str
                jobs: int = 4


            specs, tree = DocstringParser.compile_dataclass(BuildOpts)
            print([(s.name, s.flag_name) for s in specs])
            ```
        """
        node, leaves = cls._unpack_dataclass(
            dc_cls,
            default_instance=default_instance,
            only_coercible=only_coercible,
            is_root_dc=is_root_dc,
            source="init",
        )
        cls._disambiguate_leaves(leaves)
        specs = tuple(lf.final_spec for lf in leaves if lf.final_spec is not None)
        return specs, cls._freeze_dc_node(node)

    @classmethod
    def compile_callable(
        cls,
        callable_obj: Callable[..., Any],
        *,
        owner: Any = None,
        doc_source: Any = None,
        self_dc_cls: type[Any] | None = None,
    ) -> CompiledSpecs:
        r"""Compile a function or method into CLI parameter specifications and `@dataclass` trees.

        When `self_dc_cls` is provided, constructor fields on `self_dc_cls` are fused with the
        callable's own parameters and any colliding flag names are disambiguated together.

        Args:
            callable_obj (Callable[..., Any]): Function or method to compile.
            owner (Any): Optional enclosing class context for resolving forward references.
            doc_source (Any): Object to read docstrings from (defaults to `callable_obj`).
            self_dc_cls (type[Any] | None): Optional `@dataclass` class whose fields should be
                fused with `callable_obj`'s parameters.

        Returns:
            CompiledSpecs: Unified parameter specifications and dataclass blueprints.
        """
        call_leaves, call_dc_nodes, pos_params, kw_params, has_var_kw, is_async = cls._extract_callable_entries(
            callable_obj,
            owner=owner,
            doc_source=doc_source,
            source="call",
        )

        if self_dc_cls is None:
            cls._disambiguate_leaves(call_leaves)
            final_specs = tuple(lf.final_spec for lf in call_leaves if lf.final_spec is not None)
            return CompiledSpecs(
                specs=final_specs,
                pos_params=tuple(pos_params),
                kw_params=tuple(kw_params),
                dc_trees=tuple(cls._freeze_dc_node(n) for n in call_dc_nodes),
                has_var_kw=has_var_kw,
                is_async=is_async,
            )

        self_node, self_leaves = cls._unpack_dataclass(
            self_dc_cls, is_root_dc=True, only_coercible=False, source="init"
        )
        kept_init, kept_call, filtered_pos, filtered_kw, overlapped_init_only, skip_init_fields, req_overrides = (
            cls._fuse_pending_entries(
                self_leaves,
                call_leaves,
                init_direct_leaves=self_node.direct_leaves,
                call_pos_params=pos_params,
                call_kw_params=kw_params,
            )
        )

        combined = [*kept_init, *kept_call]
        cls._disambiguate_leaves(combined)

        for init_lf in self_node.direct_leaves:
            if init_lf.field_name in req_overrides:
                call_lf = req_overrides[init_lf.field_name]
                init_lf.final_name = call_lf.final_name
                init_lf.final_spec = call_lf.final_spec

        init_only_names = set(overlapped_init_only) | {lf.final_name for lf in kept_init}
        return CompiledSpecs(
            specs=cls._order_fused_specs(kept_init, kept_call),
            pos_params=filtered_pos,
            kw_params=filtered_kw,
            dc_trees=tuple(cls._freeze_dc_node(n) for n in call_dc_nodes),
            self_dc_tree=cls._freeze_dc_node(self_node),
            init_only_names=frozenset(init_only_names),
            skip_init_fields=skip_init_fields,
            has_var_kw=has_var_kw,
            is_async=is_async,
        )

    @classmethod
    def compile_bound_method(
        cls,
        owner_cls: type[Any],
        raw_method: Callable[..., Any],
    ) -> tuple[CompiledSpecs, CompiledSpecs | None]:
        r"""Compile a class constructor (`@dataclass` or `__init__`) together with an instance method.

        Produces a unified CLI flag list covering both instance creation and method invocation.

        Args:
            owner_cls (type[Any]): Class that defines `raw_method`.
            raw_method (Callable[..., Any]): Unbound method function retrieved from `owner_cls`.

        Returns:
            tuple[CompiledSpecs, CompiledSpecs | None]: A `(method_compiled, init_compiled)` pair.
                `init_compiled` is `None` when `owner_cls` is a `@dataclass` (handled via
                `self_dc_tree`) or defines no custom `__init__`.
        """
        if dataclasses.is_dataclass(owner_cls):
            return (
                cls.compile_callable(
                    raw_method,
                    owner=owner_cls,
                    doc_source=raw_method,
                    self_dc_cls=owner_cls,
                ),
                None,
            )

        has_init = any("__init__" in b.__dict__ and not cls._is_ignored_base(b) for b in owner_cls.__mro__)
        if not has_init:
            return (
                cls.compile_callable(raw_method, owner=owner_cls, doc_source=raw_method),
                None,
            )

        init_leaves, init_dc_nodes, init_pos, init_kw, init_var_kw, _ = cls._extract_callable_entries(
            owner_cls.__init__, owner=owner_cls, doc_source=owner_cls, source="init"
        )
        call_leaves, call_dc_nodes, call_pos, call_kw, call_var_kw, call_async = cls._extract_callable_entries(
            raw_method, owner=owner_cls, doc_source=raw_method, source="call"
        )
        kept_init, kept_call, filtered_call_pos, filtered_call_kw, overlapped_init_only, skip_init_fields, _ = (
            cls._fuse_pending_entries(init_leaves, call_leaves, call_pos_params=call_pos, call_kw_params=call_kw)
        )

        combined = [*kept_init, *kept_call]
        cls._disambiguate_leaves(combined)

        init_only_names = set(overlapped_init_only) | {lf.final_name for lf in kept_init}
        init_specs = tuple(lf.final_spec for lf in kept_init if lf.final_spec is not None)
        init_compiled = CompiledSpecs(
            specs=init_specs,
            pos_params=tuple(p for p in init_pos if p not in skip_init_fields),
            kw_params=tuple(k for k in init_kw if k not in skip_init_fields),
            dc_trees=tuple(cls._freeze_dc_node(n) for n in init_dc_nodes),
            skip_init_fields=skip_init_fields,
            has_var_kw=init_var_kw,
            is_async=False,
        )
        method_compiled = CompiledSpecs(
            specs=cls._order_fused_specs(kept_init, kept_call),
            pos_params=filtered_call_pos,
            kw_params=filtered_call_kw,
            dc_trees=tuple(cls._freeze_dc_node(n) for n in call_dc_nodes),
            init_only_names=frozenset(init_only_names),
            skip_init_fields=skip_init_fields,
            has_var_kw=call_var_kw,
            is_async=call_async,
        )
        return method_compiled, init_compiled

    @classmethod
    def get_callable_specs(
        cls,
        callable_obj: Callable[..., Any],
        *,
        owner: Any = None,
        doc_source: Any = None,
    ) -> list[ParameterSpec]:
        r"""Extract ordered CLI parameter specifications for a single function or method.

        Args:
            callable_obj (Callable[..., Any]): Function or method to inspect.
            owner (Any): Optional enclosing class context for resolving forward references.
            doc_source (Any): Object to read parameter docstrings from (defaults to `callable_obj`).

        Returns:
            list[ParameterSpec]: Ordered list of compiled parameter specifications.
        """
        return list(cls.compile_callable(callable_obj, owner=owner, doc_source=doc_source).specs)

    @classmethod
    def _resolve_callable(cls, target: type[Any] | Callable[..., Any]) -> Callable[..., Any]:
        r"""Resolve the underlying callable to inspect for signature parameters."""
        if isinstance(target, type):
            if cls._is_clio_command_cls(target):
                return target.__call__
            has_custom_init = any("__init__" in b.__dict__ and not cls._is_ignored_base(b) for b in target.__mro__)
            has_custom_call = any("__call__" in b.__dict__ and not cls._is_ignored_base(b) for b in target.__mro__)
            if has_custom_call and not has_custom_init:
                return target.__call__
            return target.__init__
        return target

    @classmethod
    def has_custom_call(cls, target: type[Any]) -> bool:
        r"""Check whether a class defines a concrete `__call__` method.

        Ignores abstract base declarations such as `Command.__call__`.

        Args:
            target (type[Any]): Class to check.

        Returns:
            bool: `True` when `target` implements a callable, non-abstract `__call__`.
        """
        if not any("__call__" in b.__dict__ and not cls._is_ignored_base(b) for b in target.__mro__):
            return False
        return not getattr(target.__call__, "__isabstractmethod__", False)

    @classmethod
    def get_parameter_specs(cls, target: type[Any] | Callable[..., Any]) -> list[ParameterSpec]:
        r"""Extract and cache CLI parameter specifications for a class, `@dataclass`, or callable.

        Combines function signatures, type hints, `Annotated[T, Arg(...)]` metadata, default
        values, and parsed docstrings into ordered [`ParameterSpec`][clio.arg.ParameterSpec] items.

        Args:
            target (type[Any] | Callable[..., Any]): Class, `@dataclass`, function, or method to inspect.

        Returns:
            list[ParameterSpec]: Ordered list of parameter specifications.
        """
        key = cls._cache_key(target)
        if key is not None and (cached := cls._SPEC_CACHE.get(key)) is not None:
            return list(cached)

        if isinstance(target, type) and dataclasses.is_dataclass(target):
            if cls.has_custom_call(target):
                specs = list(
                    cls.compile_callable(
                        target.__call__,
                        owner=target,
                        doc_source=target,
                        self_dc_cls=target,
                    ).specs
                )
            else:
                specs = list(cls.compile_dataclass(target)[0])
            if key is not None:
                cls._SPEC_CACHE[key] = tuple(specs)
            return specs

        callable_obj = cls._resolve_callable(target)
        eval_owner = (
            target if isinstance(target, type) else cls._eval_owner(callable_obj, None, inspect.unwrap(callable_obj))
        )
        specs = cls.get_callable_specs(callable_obj, owner=eval_owner, doc_source=target)

        if (
            not specs
            and inspect.ismethod(target)
            and isinstance(target.__self__, object)
            and dataclasses.is_dataclass(type(target.__self__))
        ):
            specs = list(cls.compile_dataclass(type(target.__self__))[0])

        if key is not None:
            cls._SPEC_CACHE[key] = tuple(specs)
        return specs

    @classmethod
    def inspect(cls, target: type[Any] | Callable[..., Any]) -> DocstringSpec:
        r"""Build and cache a complete [`DocstringSpec`][clio.docstr.DocstringSpec] for a class or callable.

        Args:
            target (type[Any] | Callable[..., Any]): Class, `@dataclass`, function, or method to inspect.

        Returns:
            DocstringSpec: Cached description, summary line, parameter help map, and parameter specs.

        Examples:
            ```python
            from clio.docstr import DocstringParser


            def fetch(url: str, timeout: float = 5.0) -> None:
                '''Download a URL with a configurable timeout.'''


            spec = DocstringParser.inspect(fetch)
            print(spec.help_text, len(spec.specs))
            ```
        """
        key = cls._cache_key(target)
        if key is not None and (cached := cls._DOC_SPEC_CACHE.get(key)) is not None:
            return cached

        description, help_text = cls.parse_description(target)
        params = cls.parse_parameters(target)
        sections = cls.parse_sections(target)
        specs = tuple(cls.get_parameter_specs(target))
        merged_params = dict(params)
        for s in specs:
            if s.docstring:
                merged_params[s.name] = s.docstring

        result = DocstringSpec(
            description=description,
            help_text=help_text,
            parameters=types.MappingProxyType(merged_params),
            specs=specs,
            sections=types.MappingProxyType(sections),
        )
        if key is not None:
            cls._DOC_SPEC_CACHE[key] = result
        return result
