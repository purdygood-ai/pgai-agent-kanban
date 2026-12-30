"""
temp_root.py — the one Python resolver for the framework temp root.

Every Python module that needs the directory the framework writes its
scratch files under calls :func:`resolve_temp_root`; none carries its own
precedence or its own last-resort path. The bash twin is ``pgai_temp_dir``
(and ``pgai_configured_temp_root``) in ``team/scripts/lib/temp.sh``; the
rows of ``team/tests/fixtures/temp_root_cases.json`` are the shared
contract both answer to.

Precedence, highest first
-------------------------
1. ``PGAI_AGENT_KANBAN_TEMP_DIR`` when set and not blank (surrounding
   whitespace is dropped).
2. ``kanban.cfg [paths] tmp_root`` joined with ``tmp_subdir``, each key
   taking its own default when absent or blank: ``tmp_root`` defaults to
   :data:`DEFAULT_TMP_ROOT` (``/tmp``) and ``tmp_subdir`` to
   :data:`DEFAULT_TMP_SUBDIR` (``pgai_kanban_tmp``) -- the defaults
   kanban.cfg_example and the config_loader.sh key registry document. A
   cfg that sets only ``tmp_root = /data`` gives ``/data/pgai_kanban_tmp``.
   kanban.cfg is found one of two ways:

   - an explicit kanban root passed by the caller: ``<kanban_root>/kanban.cfg``
     and nothing else;
   - no kanban root given: ``$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg``
     (through :func:`pgai_agent_kanban.env.resolve_kanban_root`), and when
     that variable is unset or its kanban.cfg leaves ``tmp_root`` blank, the
     kanban.cfg of the install this module itself sits in (two directories
     above ``lib/``) -- the same self-locate step temp.sh takes.
3. :data:`FALLBACK_TEMP_ROOT` when no kanban.cfg is readable -- the same
   root both defaults give.

Test scratch root
-----------------
When ``PGAI_TEST_TEMP_PARENT`` (:data:`TEST_TEMP_PARENT_ENV_VAR`) is set and
not blank -- the unit-test runner names its per-run scratch root there -- an
answer from tiers 2-3, or the fallback substituted for an override naming
``/``, that names :data:`FALLBACK_TEMP_ROOT` is replaced by
``$PGAI_TEST_TEMP_PARENT/pgai_kanban_tmp``. A fixture kanban root with no
``[paths]``, or ``tmp_root = /tmp``, therefore resolves under the scratch
root and never reaches the live one. Any other root (one below the default
root included) and a tier-1 override are returned unchanged; a
``PGAI_TEST_TEMP_PARENT`` naming ``/`` is ignored. The comparison is lexical
(no symlink is followed). ``honour_override=False`` applies it too, so with
no override both answers agree.

Values are read with :func:`pgai_agent_kanban.lib.ini.read_line_value`, the
line-for-line twin of bash ``read_ini``, so both resolvers see the same
``tmp_root`` and ``tmp_subdir`` for the same file.

The filesystem-root invariant
-----------------------------
A resolved value that canonicalises to ``/`` -- ``/``, ``///``, ``/.``,
``/tmp/..``, a ``tmp_root = /`` with ``tmp_subdir = /`` -- is replaced by
:data:`FALLBACK_TEMP_ROOT`, on every tier including the override, so no
caller is ever handed the whole filesystem as its scratch root. Only the
canonical form is compared: a value that passes comes back spelled as
configured (a trailing slash is kept, a symlinked root is not rewritten
to its target).

The resolver is read-only: it never creates the directory it names.

Private root
------------
The temp root belongs to the one OS user the kanban runs as.
:func:`ensure_temp_root` is the Python twin of temp.sh's
``pgai_temp_root_ensure`` (behind ``pgai_temp_dir``) and applies its three
rules: an absent root is created mode 0700; an existing root owned by this
user loses any group or other permission bit; a root owned by another user,
or a shared sticky folder such as a bare ``/tmp``, is refused with
:class:`TempRootRefusedError`, its message the line temp.sh prints.
:func:`temp_root_problem` asks the same questions without changing
anything, plus whether the root can be written, for a read-only reader (the
lane verdict).

Project subtree owner marker
----------------------------
Several installs may share one temp root, so a project subtree
(``<temp root>/projects/<name>/``) records which install made it: the file
:data:`PROJECT_OWNER_MARKER` in the subtree holds two lines, the canonical
path of the kanban root it was created for and that install's id. The
install id is one short random line in ``<kanban root>/``:data:`INSTALL_ID_FILE`
(:func:`install_id`); it stays the same when the install is moved, so a
folder belongs to the install that made it wherever that install is now.
temp.sh's ``pgai_project_temp_dir`` writes the marker (and the id file when
it is missing), and rewrites a marker of its own install that names another
kanban root or no id. Whose a folder is, is :func:`marker_verdict`: the
marker's id is this install's and the kanban root in it is this one or no
longer holds that id (a copy of an install has the same id at two paths; the
path then decides). A marker without an id is read as the kanban root it
names. A cleanup removes a subtree only when the marker names its own
install (:mod:`pgai_agent_kanban.cleanup.unregistered`).

When two installs have a project of the same name, the marker also decides
whose folder ``<temp root>/projects/<name>`` is: the install it names keeps
it, and the other uses ``<temp root>/projects/<name>@<hash of its own install
id>`` (:func:`project_temp_dir`, the twin of temp.sh's
``pgai_project_temp_path_into``), found again by its marker, never by its name.

Public API:
    TEMP_DIR_ENV_VAR
    TEST_TEMP_PARENT_ENV_VAR
    DEFAULT_TMP_ROOT
    DEFAULT_TMP_SUBDIR
    FALLBACK_TEMP_ROOT
    PROJECT_OWNER_MARKER
    INSTALL_ID_FILE
    OWNER_ABSENT, OWNER_NONE, OWNER_OWN, OWNER_MOVED, OWNER_FOREIGN
    resolve_temp_root(kanban_root=None, *, honour_override=True) -> str
    install_id(kanban_root) -> str
    owner_identity(kanban_root=None) -> tuple[str, str]
    read_owner_marker(folder) -> tuple[str, str] | None
    marker_verdict(named_root, named_id, own_root, own_id) -> str
    owner_verdict(folder, own_root, own_id) -> str
    project_temp_dir(temp_root, project, kanban_root=None) -> str
    TempRootRefusedError
    ensure_temp_root(path=None) -> str
    temp_root_problem(path) -> str | None
"""

from __future__ import annotations

import glob
import os
import pathlib
import re
import secrets
import stat
from typing import Union

from pgai_agent_kanban.env import resolve_kanban_root
from pgai_agent_kanban.lib import ini

__all__ = [
    "DEFAULT_TMP_ROOT",
    "DEFAULT_TMP_SUBDIR",
    "FALLBACK_TEMP_ROOT",
    "INSTALL_ID_FILE",
    "OWNER_ABSENT",
    "OWNER_FOREIGN",
    "OWNER_MOVED",
    "OWNER_NONE",
    "OWNER_OWN",
    "PROJECT_OWNER_MARKER",
    "TEMP_DIR_ENV_VAR",
    "TEST_TEMP_PARENT_ENV_VAR",
    "TempRootRefusedError",
    "ensure_temp_root",
    "install_id",
    "marker_verdict",
    "owner_identity",
    "owner_verdict",
    "project_temp_dir",
    "read_owner_marker",
    "resolve_temp_root",
    "temp_root_problem",
]

#: The environment override, tier 1.
TEMP_DIR_ENV_VAR = "PGAI_AGENT_KANBAN_TEMP_DIR"

#: A test run's scratch root; the default temp root is rebased under it.
TEST_TEMP_PARENT_ENV_VAR = "PGAI_TEST_TEMP_PARENT"

#: ``[paths] tmp_root`` when kanban.cfg leaves it absent or blank.
DEFAULT_TMP_ROOT = "/tmp"

#: ``[paths] tmp_subdir`` when kanban.cfg leaves it absent or blank.
DEFAULT_TMP_SUBDIR = "pgai_kanban_tmp"

#: The last-resort temp root, tier 3, and the value substituted for anything
#: that names the filesystem root: the two per-key defaults joined.
FALLBACK_TEMP_ROOT = f"{DEFAULT_TMP_ROOT}/{DEFAULT_TMP_SUBDIR}"

#: The file in a project subtree naming the install that created it: its
#: kanban root and install id (temp.sh's ``_PGAI_PROJECT_OWNER_MARKER``).
PROJECT_OWNER_MARKER = ".kanban-root"

#: The file in a kanban root holding the install's id (temp.sh's ``_PGAI_INSTALL_ID_FILE``).
INSTALL_ID_FILE = ".install-id"

#: What :func:`marker_verdict` says of a folder, for one install: no marker file;
#: a marker that tells nothing (unreadable, or without an id naming no kanban root
#: or one that is gone); this install's where it is; this install's from before it
#: moved; another install's.
OWNER_ABSENT = "absent"
OWNER_NONE = "none"
OWNER_OWN = "own"
OWNER_MOVED = "moved"
OWNER_FOREIGN = "foreign"

# An install id: what temp.sh's _pgai_temp_install_id_into accepts.
_INSTALL_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The blanks bash's [:space:] drops around a value (str.strip() would drop more).
_BLANKS = " \t\n\r\v\f"

_CFG_FILENAME = "kanban.cfg"
_PATHS_SECTION = "paths"

PathLike = Union[str, "os.PathLike[str]"]


def _own_install_root() -> pathlib.Path:
    """The install root this module sits in: ``<root>/pgai_agent_kanban/lib/temp_root.py``.

    Located from this file's own path (not resolved through symlinks), as
    temp.sh locates its install root from its own directory, so each tree
    finds itself and never another.
    """
    return pathlib.Path(os.path.abspath(__file__)).parents[2]


def _paths_pair(cfg: pathlib.Path) -> tuple[str, str]:
    """``(tmp_root, tmp_subdir)`` from *cfg*'s ``[paths]``; ``""`` for each one absent or unreadable.

    ``tmp_root`` comes back absolute, so every working directory gets the
    same root: ``~`` or ``~/...`` starts at the home folder (``$HOME``, else
    the home of the user the process runs as; ``~name`` is not expanded),
    and any other relative value is joined to the folder *cfg* is in. Only
    ASCII blanks are cut from either value, and a byte that is not UTF-8
    comes back as that byte when the path is used, as temp.sh reads them.
    The twin of temp.sh's ``_pgai_temp_read_pair``.
    """
    tmp_root = (ini.read_line_value(cfg, _PATHS_SECTION, "tmp_root") or "").strip(_BLANKS)
    tmp_subdir = (ini.read_line_value(cfg, _PATHS_SECTION, "tmp_subdir") or "").strip(_BLANKS)
    if tmp_root == "~" or tmp_root.startswith("~/"):
        tmp_root = os.path.expanduser(tmp_root)
    elif tmp_root and not os.path.isabs(tmp_root):
        tmp_root = os.path.join(os.path.dirname(os.path.abspath(cfg)), tmp_root)
    return tmp_root, tmp_subdir


def _configured_pair(kanban_root: PathLike | None) -> tuple[str, str]:
    """The ``[paths]`` pair tier 2 reads, from the kanban.cfg the caller's choice locates.

    An explicit kanban root that is empty or blank names no kanban.cfg, so
    nothing is read and both keys take their defaults -- as ``pgai_temp_dir``
    reads nothing for an empty path -- rather than a kanban.cfg relative to
    the working directory.
    """
    if kanban_root is not None:
        if not str(kanban_root).strip():
            return "", ""
        return _paths_pair(pathlib.Path(kanban_root) / _CFG_FILENAME)
    tmp_root = tmp_subdir = ""
    try:
        tmp_root, tmp_subdir = _paths_pair(resolve_kanban_root() / _CFG_FILENAME)
    except RuntimeError:
        pass  # PGAI_AGENT_KANBAN_ROOT_PATH unset or blank: go straight to self-locate.
    if not tmp_root:
        own_cfg = _own_install_root() / _CFG_FILENAME
        if own_cfg.is_file():
            tmp_root, tmp_subdir = _paths_pair(own_cfg)
    return tmp_root, tmp_subdir


def _names_filesystem_root(value: str) -> bool:
    """True when *value* is empty or canonicalises to ``/``."""
    return not value or os.path.realpath(value) == os.sep


def _under_test_temp_parent(value: str) -> str:
    """``$PGAI_TEST_TEMP_PARENT/pgai_kanban_tmp`` when *value* names the default root, else *value*.

    The twin of temp.sh's ``_pgai_temp_under_test_parent``: the variable is
    whitespace-trimmed and its trailing slashes dropped, blank reads as unset
    and a value naming ``/`` is ignored; the comparison is lexical
    (``abspath``, a leading ``//`` collapsed, as ``realpath -m -s`` gives
    it). Only the root itself matches, never a path below it, so the answer
    under a scratch root inside the default root is not rebased twice.
    """
    parent = os.environ.get(TEST_TEMP_PARENT_ENV_VAR, "").strip()
    if _names_filesystem_root(parent):
        return value
    canon = os.path.abspath(value)
    if canon.startswith("//"):
        canon = "/" + canon.lstrip("/")
    if canon != FALLBACK_TEMP_ROOT:
        return value
    return f"{parent.rstrip('/')}/{DEFAULT_TMP_SUBDIR}"


def resolve_temp_root(kanban_root: PathLike | None = None, *, honour_override: bool = True) -> str:
    """Return the framework temp root, resolved by the precedence in the module docstring.

    Args:
        kanban_root:     The kanban root whose kanban.cfg tier 2 reads. When
                         None, kanban.cfg is found through
                         ``PGAI_AGENT_KANBAN_ROOT_PATH`` and then this
                         module's own install root. An empty or blank root
                         reads no kanban.cfg (the per-key defaults apply).
        honour_override: When False, ``PGAI_AGENT_KANBAN_TEMP_DIR`` is
                         ignored and the answer is the root the
                         configuration alone gives (temp.sh's
                         ``pgai_configured_temp_root``), for a caller asking
                         whether a root is the framework's own.

    Returns:
        The temp root as a string, spelled as the winning tier gives it.
        Never empty and never a value that canonicalises to ``/``. The
        directory is not created.
    """
    override = os.environ.get(TEMP_DIR_ENV_VAR, "").strip() if honour_override else ""
    if override and not _names_filesystem_root(override):
        return override
    if override:
        value = FALLBACK_TEMP_ROOT
    else:
        tmp_root, tmp_subdir = _configured_pair(kanban_root)
        value = f"{tmp_root or DEFAULT_TMP_ROOT}/{tmp_subdir or DEFAULT_TMP_SUBDIR}"
        if _names_filesystem_root(value):
            value = FALLBACK_TEMP_ROOT
    return _under_test_temp_parent(value)


def _owner_root(kanban_root: PathLike | None) -> str:
    """The canonical kanban root a project folder is named for, or ``""`` when none is known.

    *kanban_root* when given and not blank, else the environment's root
    (:func:`resolve_kanban_root`, the root :func:`_configured_pair` reads
    kanban.cfg from), else this module's own install root when it holds a
    kanban.cfg -- the root temp.sh's ``_pgai_temp_owner_root_into`` gives -- with
    symlinks resolved; ``""`` when that is not an existing directory.
    """
    root = str(kanban_root).strip() if kanban_root is not None else ""
    if not root:
        try:
            root = str(resolve_kanban_root())
        except RuntimeError:
            root = ""  # no root in the environment: fall back to the self-located install.
    if not root:
        own = _own_install_root()
        if not (own / _CFG_FILENAME).is_file():
            return ""
        root = str(own)
    return os.path.realpath(root) if os.path.isdir(root) else ""


def _root_hash(text: str) -> str:
    """The 32-bit FNV-1a hash of *text*'s bytes as eight hex digits (temp.sh's ``_pgai_temp_root_hash_into``)."""
    value = 0x811C9DC5
    for byte in text.encode("utf-8", "surrogateescape"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return f"{value:08x}"


def install_id(kanban_root: PathLike) -> str:
    """The install id in ``<kanban_root>/.install-id``, or ``""``.

    The file's first line with surrounding blanks dropped; ``""`` when
    *kanban_root* is empty, the file is missing or unreadable, or the line is
    not 1 to 64 letters, digits, ``_`` or ``-``. temp.sh's
    ``_pgai_temp_install_id_into``.
    """
    root = os.fspath(kanban_root)
    if not root:
        return ""
    try:
        with open(os.path.join(root, INSTALL_ID_FILE), encoding="utf-8", errors="surrogateescape") as handle:
            value = handle.readline().rstrip("\n").strip(_BLANKS)
    except OSError:
        return ""
    return value if _INSTALL_ID_PATTERN.fullmatch(value) else ""


def _ensure_install_id(kanban_root: str) -> str:
    """:func:`install_id`, first writing a new id when *kanban_root* is a directory without the file.

    Sixteen random hex digits; the file is created exclusively, so of two
    writers racing the first wins, then read back. ``""`` when it cannot be
    written. temp.sh's ``_pgai_temp_install_id_ensure_into``.
    """
    current = install_id(kanban_root)
    path = os.path.join(kanban_root, INSTALL_ID_FILE)
    if current or not kanban_root or not os.path.isdir(kanban_root) or os.path.lexists(path):
        return current
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    except OSError:
        return install_id(kanban_root)
    with os.fdopen(handle, "w", encoding="ascii") as stream:
        stream.write(f"{secrets.token_hex(8)}\n")
    return install_id(kanban_root)


def owner_identity(kanban_root: PathLike | None = None) -> tuple[str, str]:
    """``(canonical kanban root, install id)`` of the install a folder is judged for.

    ``("", "")`` when no kanban root is known.

    The root is :func:`_owner_root` of *kanban_root* (the environment's when
    None), the id :func:`install_id` of that root.
    """
    own = _owner_root(kanban_root)
    return own, install_id(own) if own else ""


def read_owner_marker(folder: PathLike) -> tuple[str, str] | None:
    """The kanban root and install id the owner marker in *folder* records, blanks dropped.

    ``None`` when *folder* holds no marker file; ``""`` for a line the
    marker lacks (a marker written before markers held an id has one line).

    Raises:
        OSError: The marker exists but cannot be read.
    """
    path = os.path.join(os.fspath(folder), PROJECT_OWNER_MARKER)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        lines = handle.read().split("\n")
    root = lines[0].strip(_BLANKS)
    named_id = lines[1].strip(_BLANKS) if len(lines) > 1 else ""
    return root, named_id


def marker_verdict(named_root: str, named_id: str, own_root: str, own_id: str) -> str:
    """Whose folder a marker recording *named_root* and *named_id* says it is, for the install at *own_root*.

    *own_root* is the install's canonical kanban root, *own_id* its install
    id (``""`` when it has none). One of:

    * :data:`OWNER_FOREIGN` -- another install: another id; this id at a
      kanban root that still holds it (one of two copies of an install); or,
      without an id, another kanban root that exists.
    * :data:`OWNER_OWN` -- this install where it is: this id with this root,
      or, without an id, this root.
    * :data:`OWNER_MOVED` -- this id at a kanban root that no longer holds
      it: this install, moved since the marker was written.
    * :data:`OWNER_NONE` -- no id and no kanban root, or one that is gone.

    temp.sh's ``_pgai_temp_marker_verdict_into``.
    """

    def is_own_root() -> bool:
        if not named_root:
            return False
        if own_root and named_root == own_root:
            return True
        return os.path.isdir(named_root) and os.path.realpath(named_root) == own_root

    if named_id:
        if not own_id or named_id != own_id:
            return OWNER_FOREIGN
        if is_own_root():
            return OWNER_OWN
        return OWNER_FOREIGN if install_id(named_root) == own_id else OWNER_MOVED
    if is_own_root():
        return OWNER_OWN
    return OWNER_FOREIGN if named_root and os.path.isdir(named_root) else OWNER_NONE


def owner_verdict(folder: PathLike, own_root: str, own_id: str) -> str:
    """:func:`marker_verdict` of the owner marker in *folder*.

    :data:`OWNER_ABSENT` when *folder* holds none, :data:`OWNER_NONE` when it cannot be read.
    """
    try:
        fields = read_owner_marker(folder)
    except OSError:
        return OWNER_NONE
    if fields is None:
        return OWNER_ABSENT
    return marker_verdict(*fields, own_root, own_id)


def project_temp_dir(temp_root: PathLike, project: str, kanban_root: PathLike | None = None) -> str:
    """This install's temp folder for *project* under *temp_root*; no folder is created.

    With ``plain = <temp_root>/projects/<project>`` and each folder's owner
    marker judged by :func:`owner_verdict` for :func:`owner_identity` of
    *kanban_root*, the first match wins:

    1. ``plain`` is this install's where it is (:data:`OWNER_OWN`): ``plain``.
    2. A ``<plain>@*`` folder is (the first in byte order): that one.
    3. ``<plain>@<hash of the kanban root>`` or ``<plain>@<hash of the id>``
       has no marker, or a :data:`OWNER_NONE` one: that one.
    4. ``plain`` was made by this install before it moved (:data:`OWNER_MOVED`): ``plain``.
    5. A ``<plain>@*`` folder was (the first in byte order): that one.
    6. ``plain`` has no marker or a :data:`OWNER_NONE` one, no kanban root is
       known, or *project* is blank: ``plain``.
    7. ``plain`` is another install's: a new folder of this install,
       ``<plain>@<hash of the install id>`` (of the kanban root when no id can
       be had), or, when another folder has that name, the same with ``-2``,
       ``-3``, ... appended.

    Creates nothing but the install's id file, and that only in case 7 when
    there is none, so that the name given there is the one later calls find.
    The twin of temp.sh's ``pgai_project_temp_path_into``; both give the same
    path for the same temp root, project and kanban root.
    """
    plain = os.path.join(os.fspath(temp_root), "projects", project)
    own = _owner_root(kanban_root) if project else ""
    if not own:
        return plain
    own_id = install_id(own)
    plain_verdict = owner_verdict(plain, own, own_id)
    if plain_verdict == OWNER_OWN:
        return plain
    by_name = {f"{plain}@{_root_hash(own)}"}
    if own_id:
        by_name.add(f"{plain}@{_root_hash(own_id)}")
    unmarked = moved = ""
    for alternate in sorted(glob.glob(f"{glob.escape(plain)}@*")):
        if not os.path.isdir(alternate):
            continue
        verdict = owner_verdict(alternate, own, own_id)
        if verdict == OWNER_OWN:
            return alternate
        if verdict == OWNER_MOVED and not moved:
            moved = alternate
        if verdict in (OWNER_ABSENT, OWNER_NONE) and alternate in by_name and not unmarked:
            unmarked = alternate
    if unmarked:
        return unmarked
    if plain_verdict == OWNER_MOVED:
        return plain
    if moved:
        return moved
    if plain_verdict != OWNER_FOREIGN:
        return plain
    stem = f"{plain}@{_root_hash(own_id or _ensure_install_id(own) or own)}"
    name, number = stem, 2
    while os.path.lexists(name):
        name, number = f"{stem}-{number}", number + 1
    return name


#: The fix every refusal names.
_OWN_FOLDER_FIX = "point PGAI_AGENT_KANBAN_TEMP_DIR or kanban.cfg [paths] tmp_root at a folder of your own"


class TempRootRefusedError(PermissionError):
    """The temp root is another user's folder, or a shared sticky folder; the message is the one line to show."""


def _ownership_refusal(path: str, st: os.stat_result) -> str | None:
    """The refusal line for a root of another user or a sticky folder, else None."""
    uid = os.geteuid()
    if st.st_uid != uid:
        return f"temp root {path} is owned by uid {st.st_uid}, not by this user (uid {uid}); {_OWN_FOLDER_FIX}"
    if st.st_mode & stat.S_ISVTX:
        return f"temp root {path} is a shared folder (sticky bit set); {_OWN_FOLDER_FIX}"
    return None


def ensure_temp_root(path: PathLike | None = None) -> str:
    """Create or make private the temp root *path* (default :func:`resolve_temp_root`) and return it.

    The rules of temp.sh's ``pgai_temp_root_ensure`` (module docstring,
    "Private root"): absent, it is created with its parents, the root itself
    mode 0700; an existing directory owned by this user (effective uid)
    loses any group or other bit, owner bits untouched (755 -> 700); one
    already 0700 is returned as it is.

    Raises:
        TempRootRefusedError: The root is owned by another user, or has the
            sticky bit set; nothing is written there.
        OSError: The root cannot be created or changed.
    """
    root = os.fspath(path) if path is not None else resolve_temp_root()
    if not os.path.lexists(root):
        os.makedirs(root, mode=0o700, exist_ok=True)
        return root
    st = os.stat(root)
    if not stat.S_ISDIR(st.st_mode):
        return root  # the caller's write names it
    refusal = _ownership_refusal(root, st)
    if refusal is not None:
        raise TempRootRefusedError(refusal)
    if st.st_mode & 0o077:
        os.chmod(root, stat.S_IMODE(st.st_mode) & 0o700)
    return root


def temp_root_problem(path: PathLike) -> str | None:
    """Why the temp root *path* cannot be used by this user, or None when it can. Read-only.

    Unusable: another user's folder or a sticky folder (what
    :func:`ensure_temp_root` refuses), a directory this user cannot write
    and search (``os.access``; no file is created), a path that is not a
    directory, or an absent root whose nearest existing parent this user
    cannot write and search, so it cannot be created. A root of this user
    that is merely open to others is usable: the next call makes it private.
    """
    root = os.fspath(path)
    try:
        st = os.stat(root)
    except FileNotFoundError:
        parent = os.path.dirname(os.path.abspath(root))
        while parent != os.sep and not os.path.exists(parent):
            parent = os.path.dirname(parent)
        if os.path.isdir(parent) and os.access(parent, os.W_OK | os.X_OK):
            return None
        return f"temp root {root} does not exist and cannot be created: {parent} is not writable by this user"
    except OSError as exc:
        return f"temp root {root} cannot be read: {exc.strerror or exc}"
    if not stat.S_ISDIR(st.st_mode):
        return f"temp root {root} is not a directory"
    refusal = _ownership_refusal(root, st)
    if refusal is not None:
        return refusal
    if not os.access(root, os.W_OK | os.X_OK):
        return f"temp root {root} is not writable by this user"
    return None
