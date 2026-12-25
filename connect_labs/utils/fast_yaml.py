"""Reading a big YAML file: PyYAML's C parser, about ten times faster than `yaml.safe_load` and as safe."""

import yaml

_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def safe_load(stream):
    return yaml.load(stream, Loader=_LOADER)  # noqa: S506 - a safe loader, in C
