"""Errors the plugin API raises; apart so its submodules can raise them without the package."""


class PluginError(Exception):
    """A registration mistake; the message names what and why."""
