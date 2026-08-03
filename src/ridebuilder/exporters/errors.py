"""Export failure types shared by all artifact formats."""


class ExportError(RuntimeError):
    """A route artifact could not be serialized or written."""
