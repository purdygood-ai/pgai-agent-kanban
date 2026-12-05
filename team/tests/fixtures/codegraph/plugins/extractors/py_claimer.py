"""A project extractor that claims ``.py``, which a shipped extractor already reads."""


class PyLines(Extractor):  # noqa: F821 — provided by the loader
    name = "py_lines"
    language = "python"
    extensions = (".py",)

    def extract(self, path, data):
        return ExtractResult()  # noqa: F821


EXTRACTOR = PyLines()
