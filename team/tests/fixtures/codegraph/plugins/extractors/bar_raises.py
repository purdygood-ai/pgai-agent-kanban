"""A project extractor that claims ``.bar`` and raises on every file it reads."""


class BarRaises(Extractor):  # noqa: F821 — provided by the loader
    name = "bar_raises"
    language = "bar"
    extensions = (".bar",)

    def extract(self, path, data):
        raise RuntimeError("the bar reader is not finished")


EXTRACTOR = BarRaises()
