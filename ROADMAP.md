# Roadmap

`clio`'s roadmap is **guided by user demand**. Rather than speculating on features ahead of real-world usage, priorities are driven by workflows, feedback, and feature requests opened on [GitHub Issues](https://github.com/tomdstanton/clio/issues), while preserving `clio`'s core invariants: zero third-party runtime dependencies, pure Python `3.14+`, and fast startup and dispatch.

## Planned

### Pydantic `BaseModel` Compatibility

`clio` already works with `@pydantic.dataclasses.dataclass` and JSON-validated fields via `Annotated[MyModel, Arg(parser=MyModel.model_validate_json)]`. Planned first-class `BaseModel` support will extend this with zero runtime dependencies (`dependencies = []`) by duck-typing on `model_fields` and `.model_dump()`:

- **Recursive flag unpacking**: unpack `BaseModel` parameters into CLI flags with the same semantics as standard `@dataclass` parameters—including per-field collision auto-prefixing, `Arg(group=...)` inheritance, and lazy `Model | None = None` hydration.
- **Structured `--json` serialization**: automatically serialize returned `BaseModel` instances via `.model_dump()` in `AgentResult.serialize()`.

## Requesting Features

Have a workflow or integration you'd like `clio` to support? Open an issue on [GitHub Issues](https://github.com/tomdstanton/clio/issues) describing your use case—demand directly shapes what gets built next.
