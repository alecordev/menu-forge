"""Typed configuration model and TOML loader.

Loading is strict: unknown keys, wrong types and duplicate ids are errors that
name the offending location, because a silently ignored typo in a menu entry
that deletes files is worse than a refusal to start.
"""

import dataclasses
import json
import os
import re
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping
from importlib import resources
from pathlib import Path
from typing import Any

from menuforge.core import hotkey, lock, paths
from menuforge.core.options import build, opt
from menuforge.errors import ConfigError, OptionError


@dataclasses.dataclass(slots=True)
class Settings:
    menu_title: str = opt("MenuForge", help="Text of the top-level cascading menu")
    quick_title: str = opt("MenuForge Quick", help="Text of the second menu, for [[quick]]")
    submenu: bool = opt(True, help="Group all [[menu]] entries under one cascading menu")
    icon: str = opt("", help="Icon for the cascading menu ('file.ico' or 'lib.dll,3')")
    workers: int = opt(0, help="Worker threads for I/O-heavy commands (0 = automatic)")
    debounce_ms: int = opt(150, help="How long to wait for more selected items from Explorer")
    preview_destructive: bool = opt(True, help="Show a dry-run preview before destructive commands")
    show_summary: bool = opt(False, help="Always show the result window, not only on errors")
    journal: bool = opt(True, help="Record moves and renames so they can be undone")
    journal_keep: int = opt(50, help="Number of undo batches to keep")
    plugin_paths: list[str] = opt(factory=list, help="Folders or .py files to load plugins from")
    terminal: str = opt(
        "cmd",
        choices=("auto", "wt", "pwsh", "powershell", "cmd"),
        help="What 'Terminal here' opens: cmd (Command Prompt), powershell, pwsh, wt (Windows "
        "Terminal), or auto (the newest one installed)",
    )
    clear_secrets_after: int = opt(
        60, help="Seconds until a copied secret or password is cleared (0 = never)"
    )
    token_bytes: int = opt(8, help="Random bytes in 'Token (hex)'; 8 makes 16 characters")


@dataclasses.dataclass(slots=True)
class When:
    """Conditions under which a menu entry is shown."""

    files: bool = opt(True)
    dirs: bool = opt(True)
    background: bool = opt(False, help="Show when right-clicking empty space inside a folder")
    drives: bool = opt(False)
    computer: bool = opt(False, help="Show on This PC; only for commands that need no file")
    extensions: list[str] = opt(factory=list, help="Only for these file extensions")
    min: int = opt(1)
    max: int | None = opt(None)
    shift: bool = opt(False, help="Only show while Shift is held")


@dataclasses.dataclass(slots=True)
class MenuEntry:
    id: str = ""
    title: str = ""
    command: str = ""
    options: dict[str, Any] = dataclasses.field(default_factory=dict)
    ask: list[str] = dataclasses.field(default_factory=list)
    icon: str = ""
    when: When | None = None
    preview: bool | None = None
    enabled: bool = True
    separator: bool = False
    items: list["MenuEntry"] = dataclasses.field(default_factory=list)

    @property
    def is_submenu(self) -> bool:
        return bool(self.items) and not self.command

    def walk(self) -> Iterator["MenuEntry"]:
        yield self
        for child in self.items:
            yield from child.walk()


@dataclasses.dataclass(slots=True)
class Config:
    settings: Settings = dataclasses.field(default_factory=Settings)
    menu: list[MenuEntry] = dataclasses.field(default_factory=list)
    quick: list[MenuEntry] = dataclasses.field(default_factory=list)
    sendto: list[MenuEntry] = dataclasses.field(default_factory=list)
    hotkeys: dict[str, str] = dataclasses.field(default_factory=dict)  # entry id -> "Ctrl+Alt+U"
    source: Path | None = None

    def entries(self) -> Iterator[MenuEntry]:
        """Every command entry (both menus and Send To), depth-first."""
        for top in (*self.menu, *self.quick, *self.sendto):
            for entry in top.walk():
                if entry.command:
                    yield entry

    def find(self, entry_id: str) -> MenuEntry | None:
        return next((e for e in self.entries() if e.id == entry_id), None)

    def shown(self, entry: MenuEntry) -> bool:
        """False when the entry, or a submenu it is in, is switched off."""
        return any(shown for _ref, known, shown in refs(self) if known is entry)


_ENTRY_KEYS = {f.name for f in dataclasses.fields(MenuEntry)}
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slug(text: str) -> str:
    return _SLUG_RE.sub("-", text.lower()).strip("-")


def _table(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a table")
    return value


def _typed[T](value: Any, kind: type[T], where: str) -> T:
    if not isinstance(value, kind) or (kind is not bool and isinstance(value, bool)):
        raise ConfigError(f"{where}: expected {kind.__name__}, got {type(value).__name__}")
    return value


def _entry(raw: Any, where: str, *, sendto: bool = False) -> MenuEntry:
    raw = dict(_table(raw, where))
    if sendto and "name" in raw:
        raw["title"] = raw.pop("name")
    if unknown := set(raw) - _ENTRY_KEYS:
        raise ConfigError(
            f"{where}: unknown key(s) {sorted(unknown)}; allowed: {sorted(_ENTRY_KEYS)}"
        )
    # Keys that would be silently ignored are mistakes: say so instead.
    if raw.get("separator") is True:
        extra = set(raw) - {"separator", "enabled"}
        kind = "a separator"
    elif "items" in raw:
        extra = set(raw) & {"options", "ask", "when", "preview"}
        kind = "a submenu"
    elif sendto:
        extra = set(raw) & {"when", "preview", "items", "separator"}
        kind = "a Send To entry"
    else:
        extra, kind = set(), ""
    if extra:
        raise ConfigError(f"{where}: {kind} cannot have {sorted(extra)}")
    entry = MenuEntry()
    for key in ("id", "title", "command", "icon"):
        if key in raw:
            setattr(entry, key, _typed(raw[key], str, f"{where}.{key}"))
    for key in ("enabled", "separator"):
        if key in raw:
            setattr(entry, key, _typed(raw[key], bool, f"{where}.{key}"))
    if "preview" in raw:
        entry.preview = _typed(raw["preview"], bool, f"{where}.preview")
    if "options" in raw:
        entry.options = dict(_table(raw["options"], f"{where}.options"))
    if "ask" in raw:
        entry.ask = [
            _typed(a, str, f"{where}.ask") for a in _typed(raw["ask"], list, f"{where}.ask")
        ]
    if "when" in raw:
        table = _table(raw["when"], f"{where}.when")
        _strict(When, table, f"{where}.when")
        try:
            entry.when = build(When, table)
        except OptionError as exc:
            raise ConfigError(f"{where}.when: {exc}") from None
        when = entry.when
        if when.min < 0 or (when.max is not None and when.max < 1):
            raise ConfigError(f"{where}.when: min cannot be negative and max must be at least 1")
        if when.max is not None and when.min > when.max:
            raise ConfigError(f"{where}.when: min ({when.min}) is larger than max ({when.max})")
        if not (when.files or when.dirs or when.background or when.drives or when.computer):
            raise ConfigError(f"{where}.when: the entry would never be shown")
    if "items" in raw:
        items = _typed(raw["items"], list, f"{where}.items")
        entry.items = [_entry(item, f"{where}.items[{i}]") for i, item in enumerate(items)]

    if entry.separator:
        if entry.command or entry.items:
            raise ConfigError(f"{where}: a separator cannot have a command or items")
    elif entry.command and entry.items:
        raise ConfigError(f"{where}: an entry has either 'command' or 'items', not both")
    elif not entry.command and not entry.items:
        raise ConfigError(f"{where}: needs 'command', 'items' or 'separator = true'")
    elif entry.is_submenu and not entry.title:
        raise ConfigError(f"{where}: a submenu needs a 'title'")
    if sendto and not entry.title:
        raise ConfigError(f"{where}: a Send To entry needs a 'name'")
    return entry


def _strict(options_cls: type, table: Mapping[str, Any], where: str) -> None:
    """Config values must already have the right TOML type (no "4" for 4)."""
    from menuforge.core.options import schema

    names = {bool: "true/false", int: "a whole number", float: "a number", str: "text"}
    specs = {s.name: s for s in schema(options_cls)}
    for key, value in table.items():
        spec = specs.get(key.replace("-", "_"))
        if spec is None:
            continue  # build() reports unknown keys
        kind = spec.type if spec.type in names else str
        values = value if spec.multiple else [value]
        if spec.multiple and not isinstance(value, list):
            raise ConfigError(f"{where}.{key}: expected a list")
        for item in values:
            ok = isinstance(item, kind) and (kind is bool or not isinstance(item, bool))
            if kind is float and isinstance(item, int) and not isinstance(item, bool):
                ok = True
            if not ok:
                raise ConfigError(f"{where}.{key}: expected {names[kind]}, got {item!r}")


def parse(data: Mapping[str, Any], source: Path | None = None) -> Config:
    """Build a validated Config from parsed TOML."""
    if unknown := set(data) - {"settings", "hotkeys", "menu", "quick", "sendto"}:
        raise ConfigError(f"unknown top-level key(s): {sorted(unknown)}")
    table = _table(data.get("settings", {}), "settings")
    _strict(Settings, table, "settings")
    try:
        settings = build(Settings, table)
    except OptionError as exc:
        raise ConfigError(f"settings: {exc}") from None
    for name in ("menu_title", "quick_title"):
        if not getattr(settings, name).strip():
            raise ConfigError(f"settings.{name}: must not be empty")
    for name, low, high in (
        ("workers", 0, 256),
        ("debounce_ms", 0, 10_000),
        ("journal_keep", 1, 100_000),
        ("clear_secrets_after", 0, 3600),
        ("token_bytes", 1, 1024),
    ):
        if not low <= getattr(settings, name) <= high:
            raise ConfigError(f"settings.{name}: must be between {low} and {high}")
    # Relative plugin paths belong to the config file, never to whatever folder the
    # process happens to start in (Explorer starts us in the clicked folder).
    base = source.parent if source else None
    resolved = []
    for raw_path in settings.plugin_paths:
        plugin = Path(os.path.expandvars(raw_path)).expanduser()
        if not plugin.is_absolute():
            if base is None:
                raise ConfigError(f"settings.plugin_paths: {raw_path!r} must be absolute")
            plugin = base / plugin
        resolved.append(os.path.abspath(plugin))
    settings.plugin_paths = resolved
    menu, quick = (
        [
            _entry(raw, f"{section}[{i}]")
            for i, raw in enumerate(_typed(data.get(section, []), list, section))
        ]
        for section in ("menu", "quick")
    )
    sendto = [
        _entry(raw, f"sendto[{i}]", sendto=True)
        for i, raw in enumerate(_typed(data.get("sendto", []), list, "sendto"))
    ]
    for entry in sendto:
        if not entry.command:
            raise ConfigError(f"sendto '{entry.title}': needs a 'command'")
        entry.id = entry.id or f"sendto-{slug(entry.title)}"
    config = Config(settings=settings, menu=menu, quick=quick, sendto=sendto, source=source)

    seen: dict[str, str] = {}
    for entry in config.entries():
        entry.id = entry.id or slug(entry.title or entry.command)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", entry.id):
            raise ConfigError(f"entry id {entry.id!r}: use only letters, digits, '-', '_' and '.'")
        key = entry.id.lower()  # ids become registry key and file names: case-insensitive
        if key in seen:
            raise ConfigError(
                f"duplicate entry id '{entry.id}' (commands '{seen[key]}' and "
                f"'{entry.command}'); give one of them an explicit 'id'"
            )
        seen[key] = entry.command
    submenus: set[str] = set()
    tops = (*config.menu, *config.quick)
    for entry in (e for top in tops for e in top.walk() if e.is_submenu and e.id):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", entry.id):
            raise ConfigError(
                f"submenu id {entry.id!r}: use only letters, digits, '-', '_' and '.'"
            )
        if entry.id.lower() in submenus:
            raise ConfigError(f"duplicate submenu id '{entry.id}'; each submenu needs its own")
        submenus.add(entry.id.lower())
    config.hotkeys = _hotkeys(_table(data.get("hotkeys", {}), "hotkeys"), config)
    return config


def _hotkeys(table: Mapping[str, Any], config: Config) -> dict[str, str]:
    entries = {entry.id.lower(): entry.id for entry in config.entries()}
    found: dict[str, str] = {}
    for raw, keys in table.items():
        where = f"hotkeys.{raw}"
        if raw.lower() not in entries:
            raise ConfigError(f"{where}: there is no menu entry with this id")
        try:
            text = hotkey.name(hotkey.code(_typed(keys, str, where)))
        except ValueError as exc:
            raise ConfigError(f"{where}: {exc}") from None
        entry_id = entries[raw.lower()]
        if entry_id in found:
            raise ConfigError(f"{where}: this entry is listed twice")
        if other := next((e for e, used in found.items() if used == text), None):
            raise ConfigError(f"{where}: {text} is already used for '{other}'")
        found[entry_id] = text
    return found


def default_text(*, full: bool = False) -> str:
    """A commented configuration shipped with the package: the short default menu, used when
    there is no file, or the full one, which is only ever a starting point or an example."""
    name = "full.toml" if full else "default.toml"
    return resources.files("menuforge.config").joinpath(name).read_text("utf-8")


def load(path: Path | None = None, *, state: bool = True) -> Config:
    """Load the user's config, or the built-in default when none exists.

    An explicitly given ``path`` must exist. Entries switched off with
    ``menuforge config disable`` come back with ``enabled = False`` unless
    ``state`` is false.
    """
    explicit = path is not None
    path = path or paths.config_path()
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise ConfigError(f"{path}: {exc}") from None
        try:
            config = parse(data, path)
        except ConfigError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    elif explicit:
        raise ConfigError(f"config file not found: {path}")
    else:
        config = parse(tomllib.loads(default_text()))
    if state:
        switch_off(config, _disabled(config))
    return config


def from_bytes(text: bytes | None, switches: bytes | None, path: Path) -> Config:
    """What ``load`` would give if the two files had this content."""
    try:
        config = parse(tomllib.loads(default_text() if text is None else text.decode("utf-8")),
                       None if text is None else path)  # fmt: skip
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from None
    if switches is not None:
        switch_off(config, _current(config, _listed(switches, state_path(path))))
    return config


def switch_off(config: Config, disabled: set[str]) -> None:
    if disabled:
        for ref, entry, _shown in refs(config):
            if ref.lower() in disabled:
                entry.enabled = False


# ------------------------------------------------------- switching entries off
#
# `menuforge config disable <ref>` must not rewrite the user's hand-edited TOML
# (comments and layout would be lost), so the switched-off refs live in a small
# JSON file next to the config: {"disabled": ["ref", ...]}.


def state_path(source: Path | None) -> Path:
    """Where the on/off state for the config loaded from ``source`` is kept."""
    return (source or paths.config_path()).with_suffix(".state.json")


def refs(config: Config) -> Iterator[tuple[str, MenuEntry, bool]]:
    """(ref, entry, shown) for everything that can be switched: a command entry is
    referred to by its id, a submenu by '@' + its id. A submenu without an id goes by its
    title instead (nested: '@tools/extra'), so renaming it gives it a new ref."""
    for ref, _by_title, entry, shown in _refs(config):
        yield ref, entry, shown


def _refs(config: Config) -> Iterator[tuple[str, str, MenuEntry, bool]]:
    """Like ``refs``, plus the ref a submenu has when ids are ignored."""

    def walk(
        entries: list[MenuEntry], prefix: str, titles: str, shown: bool
    ) -> Iterator[tuple[str, str, MenuEntry, bool]]:
        for entry in entries:
            if entry.separator:
                continue
            on = shown and entry.enabled
            if entry.is_submenu:
                by_title = titles + slug(entry.title)
                ref = f"@{entry.id}" if entry.id else prefix + slug(entry.title)
                yield ref, by_title, entry, on
                yield from walk(entry.items, ref + "/", by_title + "/", on)
            else:
                yield entry.id, entry.id, entry, on

    yield from walk(config.menu, "@", "@", True)
    yield from walk(config.quick, "@quick/", "@quick/", True)
    yield from walk(config.sendto, "@sendto/", "@sendto/", True)


def _disabled(config: Config) -> set[str]:
    """The switched-off refs. One that was saved before its submenu had an id is
    translated, so that giving a submenu an id does not switch it on again."""
    return _current(config, read_disabled(config.source))


def _current(config: Config, listed: set[str]) -> set[str]:
    if not listed:
        return listed
    rows = [(ref.lower(), by_title.lower()) for ref, by_title, _entry, _shown in _refs(config)]
    current = {ref for ref, _by_title in rows}
    translate = {by_title: ref for ref, by_title in rows if by_title not in current}
    return {translate.get(ref, ref) for ref in listed}


def stale_refs(config: Config) -> list[str]:
    """Switched-off refs that no longer name anything: deleted, or a renamed submenu."""
    return sorted(_disabled(config) - {ref.lower() for ref, _entry, _shown in refs(config)})


def read_disabled(source: Path | None) -> set[str]:
    path = state_path(source)
    try:
        text = path.read_bytes()
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise ConfigError(
            f"{path}: cannot read ({exc}); delete it to re-enable everything"
        ) from None
    return _listed(text, path)


def _listed(text: bytes, path: Path) -> set[str]:
    try:
        data = json.loads(text.decode("utf-8"))
    except ValueError as exc:
        raise ConfigError(
            f"{path}: cannot read ({exc}); delete it to re-enable everything"
        ) from None
    listed = data.get("disabled") if isinstance(data, dict) else None
    if not isinstance(listed, list) or not all(isinstance(ref, str) for ref in listed):
        raise ConfigError(
            f'{path}: expected {{"disabled": ["id", ...]}}; delete it to re-enable everything'
        )
    return {ref.lower() for ref in listed}


def state_bytes(disabled: set[str]) -> bytes:
    return json.dumps({"disabled": sorted(disabled)}, indent=2).encode("utf-8")


@lock.settings()
def set_enabled(path: Path | None, wanted: list[str], enabled: bool) -> list[str]:
    """Switch entries on or off by ref. Returns the refs as the config spells them."""
    config = load(path, state=False)
    known = {ref.lower(): (ref, entry) for ref, entry, _shown in refs(config)}
    uses = Counter(ref.lower() for ref, _entry, _shown in refs(config))
    disabled = _disabled(config) & set(known)  # forget entries that are gone
    changed = []
    for raw in wanted:
        key = raw.lower()
        if key not in known:
            raise ConfigError(f"no menu entry '{raw}'; see 'menuforge config list'")
        ref, entry = known[key]
        if enabled and not entry.enabled:
            raise ConfigError(
                f"'{ref}' is switched off in the config file itself (enabled = false); "
                "change it there"
            )
        if not enabled and uses[key] > 1:
            raise ConfigError(
                f"'{ref}' stands for {uses[key]} submenus, so it would switch off all of them; "
                "give them titles that differ in letters a-z or digits"
            )
        if enabled:
            disabled.discard(key)
        else:
            disabled.add(key)
        changed.append(ref)
    target = state_path(config.source)
    temp = target.with_name(target.name + ".partial")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_bytes(state_bytes(disabled))
        os.replace(temp, target)
    except OSError as exc:
        raise ConfigError(f"{target}: cannot write ({exc}); nothing was changed") from None
    return changed


def validate_commands(config: Config) -> list[str]:
    """Check every entry against the command registry. Returns problems found."""
    from menuforge.core.options import schema
    from menuforge.core.registry import registry
    from menuforge.errors import CommandError

    registry.load_plugins(config.settings.plugin_paths)
    problems = []
    for entry in config.entries():
        try:
            cls = registry.get(entry.command)
        except CommandError as exc:
            problems.append(f"entry '{entry.id}': {exc}")
            continue
        if entry.id in config.hotkeys and cls.accepts.min > 0:
            problems.append(
                f"hotkeys.{entry.id}: '{entry.command}' works on selected files, and a keyboard "
                "shortcut has none"
            )
        if entry.when is not None and entry.when.computer and cls.accepts.min > 0:
            problems.append(
                f"entry '{entry.id}': '{entry.command}' works on selected files, and This PC "
                "(computer) has none"
            )
        specs = {s.name: s for s in schema(cls.Options)}
        asked = {a.replace("-", "_") for a in entry.ask}
        problems.extend(
            f"entry '{entry.id}': 'ask' names unknown option '{name}'"
            for name in sorted(asked - set(specs))
        )
        # Options that are neither preset nor asked for must have defaults.
        probe = dict(entry.options)
        for name, spec in specs.items():
            if name not in {k.replace("-", "_") for k in probe} and (spec.prompt or name in asked):
                probe[name] = spec.default if not spec.required else _placeholder(spec.type)
        try:
            build(cls.Options, probe)
        except OptionError as exc:
            problems.append(f"entry '{entry.id}': {exc}")
    return problems


def _placeholder(kind: type) -> Any:
    return {bool: False, int: 1, float: 1.0}.get(kind, "x")
