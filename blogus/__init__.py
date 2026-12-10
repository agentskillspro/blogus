"""blogus: know when a prompt or agent skill your product depends on changes."""

__version__ = "0.4.0"

__all__ = ["__version__", "load_prompt"]


def __getattr__(name):
    if name == "load_prompt":
        from blogus.runtime import load_prompt

        return load_prompt
    raise AttributeError(f"module 'blogus' has no attribute {name!r}")
