"""Tests of scripts/dashboard/lint_pane_refresh_cadence.py, run over a small window census and session script.

The ``--check`` of generate_window_docs.py, which holds the written window layout to the same census, is
tested here too.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.dashboard import generate_window_docs, lint_pane_refresh_cadence

CENSUS = """\
W\t0\tboard\t-\t3
P\t0\t-\t0\tLeft\tbugs.sh\tbugs.sh
C\t0\t-\t0\t10\tpause\tchange
P\t0\t-\t1\tMiddle\tlogs.sh\tlogs.sh
C\t0\t-\t1\tstream\tpause\t-
P\t0\t-\t2\tRight\t(interactive bash)\tN/A -- interactive shell
C\t0\t-\t2\t-\tpause\t-
"""
CREATE_SH = """\
# CENSUS-EXEMPT-PANES:BEGIN
#   board.2
# CENSUS-EXEMPT-PANES:END
BUGS_CMD="${DIR}/cadence-loop.sh --interval 10 --redraw change -- ${DIR}/bugs.sh"
LOGS_CMD="${DIR}/cadence-loop.sh --stream --interval 5 -- ${DIR}/logs.sh"
dashboard_send_armed_keys "board.0" "${BUGS_CMD}"
dashboard_send_armed_keys "board.1" "${LOGS_CMD}"
dashboard_send_armed_keys "board.2" "exec bash"
"""
LOOP = "${DIR}/cadence-loop.sh --interval 10 --redraw change -- "

LAYOUT_TEXTS = {
    "create.sh": "# CENSUS-GENERATED:BEGIN window-order\n# CENSUS-GENERATED:END window-order\n",
    "DASHBOARD-PANES.md": (
        "<!-- CENSUS-GENERATED:BEGIN window=0 variant=- -->\n<!-- CENSUS-GENERATED:END window=0 variant=- -->\n"
    ),
    "dashboard.md": ("<!-- CENSUS-GENERATED:BEGIN window-tour -->\n<!-- CENSUS-GENERATED:END window-tour -->\n"),
}


def _exit_status(main: Callable[[list[str]], int], argv: list[str]) -> int | str | None:
    """The exit status *main* gives, whether it returns it or raises it."""
    try:
        return main(argv)
    except SystemExit as stop:
        return stop.code


def _lint(folder: Path, create_sh: str, census: str) -> int | str | None:
    (folder / "create.sh").write_text(create_sh, encoding="utf-8")
    (folder / "windows.census").write_text(census, encoding="utf-8")
    argv = ["--create-sh", str(folder / "create.sh"), "--census", str(folder / "windows.census")]
    return _exit_status(lint_pane_refresh_cadence.main, argv)


def _window_docs(folder: Path, *options: str) -> int | str | None:
    """Run the layout generator on the census and the three layout texts in *folder*."""
    argv = ["--census", str(folder / "windows.census"), "--create-sh", str(folder / "create.sh")]
    argv += ["--dashboard-panes", str(folder / "DASHBOARD-PANES.md"), "--dashboard-md", str(folder / "dashboard.md")]
    return _exit_status(generate_window_docs.main, [*options, *argv])


def _rendered_layout(folder: Path, census: str) -> Path:
    """A folder holding *census* and the three layout texts generated from it."""
    folder.mkdir()
    for name, text in {**LAYOUT_TEXTS, "windows.census": census}.items():
        (folder / name).write_text(text, encoding="utf-8")
    assert _window_docs(folder) == 0
    return folder


@pytest.mark.rule("DASH-14")
def test_panes_that_run_as_the_census_declares_are_not_reported(tmp_path):
    assert _lint(tmp_path, CREATE_SH, CENSUS) == 0


@pytest.mark.rule("DASH-14")
@pytest.mark.parametrize(
    ("create_sh", "census", "named"),
    [
        pytest.param(CREATE_SH.replace(LOOP, ""), CENSUS, "board.0", id="no-refresh-loop"),
        pytest.param(CREATE_SH.replace(" --redraw change", ""), CENSUS, "board.0", id="no-redraw-class"),
        pytest.param(
            CREATE_SH.replace("--redraw change", "--redraw periodic"), CENSUS, "board.0", id="other-redraw-class"
        ),
        pytest.param(
            CREATE_SH, CENSUS.replace("C\t0\t-\t0\t10\tpause\tchange\n", ""), "pane 0", id="no-cadence-in-the-census"
        ),
    ],
)
def test_a_refresh_pane_outside_the_census_cadence_is_reported(tmp_path, capsys, create_sh, census, named):
    assert _lint(tmp_path, create_sh, census) == 1
    assert named in capsys.readouterr().err


@pytest.mark.rule("DASH-14")
@pytest.mark.parametrize("stale", list(LAYOUT_TEXTS))
def test_a_layout_text_left_from_an_earlier_census_fails_the_check(tmp_path, capsys, stale):
    earlier = _rendered_layout(tmp_path / "earlier", CENSUS.replace("board", "tasks").replace("bugs.sh", "tasks.sh"))
    layout = _rendered_layout(tmp_path / "layout", CENSUS)
    assert _window_docs(layout, "--check") == 0

    old_text = (earlier / stale).read_text(encoding="utf-8")
    (layout / stale).write_text(old_text, encoding="utf-8")
    capsys.readouterr()

    assert _window_docs(layout, "--check") == 1
    assert stale in capsys.readouterr().err
    assert (layout / stale).read_text(encoding="utf-8") == old_text
