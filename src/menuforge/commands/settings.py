"""settings: the window in which everything can be set."""

from menuforge.commands.generate import Quick
from menuforge.core.context import Context
from menuforge.core.options import NoOptions


class OpenSettings(Quick):
    name = "settings"
    title = "MenuForge settings"
    description = "Open a window to change the menus, keyboard shortcuts and settings."
    Options = NoOptions

    def run(self, ctx: Context, opts: NoOptions) -> None:
        if ctx.dry_run:
            ctx.report.add("open", self.title, status="planned")
            return
        ctx.prompter.open_settings(ctx.config_path)
