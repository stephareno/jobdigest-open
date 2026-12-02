# extras.py — optional maintainer-only extensions (PUB-23)
#
# The maintainer's private repository carries a maintainer/ package: features
# only she uses, kept out of the public template. The export never ships that
# package (no allowlist line matches it), so in a public copy every hook below
# returns its neutral default and no code path reaches it. Shipped code asks
# for a hook by name through get(); it never imports maintainer/ itself.

try:
    import maintainer as _maintainer
except ModuleNotFoundError as e:                      # absent in the public template
    if e.name != "maintainer":
        raise
    _maintainer = None


def present():
    return _maintainer is not None


def get(name, default):
    """The maintainer package's `name`, or `default` when there is none."""
    return getattr(_maintainer, name, default) if _maintainer is not None else default
