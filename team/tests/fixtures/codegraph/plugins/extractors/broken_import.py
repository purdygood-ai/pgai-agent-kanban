"""A project extractor that cannot be imported: the library it needs is not installed.

Had it loaded it would claim ``.rb``, so the root's Ruby file stays uncovered.
"""

import a_library_that_is_not_installed  # noqa: F401


class RubyLines(Extractor):  # noqa: F821 — provided by the loader
    name = "ruby_lines"
    language = "ruby"
    extensions = (".rb",)

    def extract(self, path, data):
        return ExtractResult()  # noqa: F821


EXTRACTOR = RubyLines()
