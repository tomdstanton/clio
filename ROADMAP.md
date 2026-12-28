# Roadmap

clio's roadmap is **guided by user demand**. Rather than building features on speculation, priorities follow real workflows, feedback, and feature requests shared on [GitHub Issues](https://github.com/tomdstanton/clio/issues), while keeping clio's core promises intact: zero third-party dependencies, pure Python 3.14+, and fast startup.

## Planned

### Pydantic Model Support

clio already works with [Pydantic dataclasses](https://docs.pydantic.dev/latest/concepts/dataclasses/) and [JSON](https://www.json.org/) strings parsed through [Arg](https://tomdstanton.github.io/clio/reference/clio/arg/#clio.arg.Arg) (`Annotated[MyModel, Arg(parser=MyModel.model_validate_json)]`). Planned built-in support for [Pydantic BaseModel](https://docs.pydantic.dev/latest/concepts/models/) classes will keep clio free of third-party dependencies by inspecting standard model fields and `.model_dump()` directly:

- **Automatic command-line options**: Turn model fields into command-line flags just like standard Python [dataclasses](https://docs.python.org/3/library/dataclasses.html), including automatic prefixes when two parameters share field names, shared option groups, and optional models that default to `None`.
- **Automatic `--json` output**: Convert returned [Pydantic](https://docs.pydantic.dev/) models cleanly through [AgentResult](https://tomdstanton.github.io/clio/reference/clio/agent/#clio.agent.AgentResult) when a user passes `--json`.

## Requesting Features

Have a workflow or library you would like clio to support? Open an issue on [GitHub Issues](https://github.com/tomdstanton/clio/issues) describing what you are trying to build, because user demand directly decides what comes next.
