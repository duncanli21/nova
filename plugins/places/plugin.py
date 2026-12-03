"""Places: the get_around tool (nearby businesses, trips by transit, walking, driving or cycling
around the home), over OpenStreetMap services, or Google's when GOOGLE_MAPS_API_KEY is set and
inside the monthly free caps. Home is the geocoded home_address when it is set, with the
home_position slot, else the home_lat / home_lon settings, as its bias and its fallback; without
an address it is the slot, else the settings. None of them is ever logged or returned."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from . import home, places, service
from .places import GET_AROUND_SPEC, GET_AROUND_TOOL

plugin = Plugin()

# The tool's own budget (places.get_around's total_s) and room to answer after it: 11 + 2 = 13 s.
GET_AROUND_BUDGET_S = 11.0
GET_AROUND_MARGIN_S = 2.0
GET_AROUND_TIMEOUT_S = GET_AROUND_BUDGET_S + GET_AROUND_MARGIN_S


@plugin.check
def home_settings(ctx) -> str | None:
    return service.home_setting_problem(ctx.config["home_lat"], ctx.config["home_lon"])


@plugin.on("server_start")
def warm_home(ctx):
    # Kept so that the warm-up, here and when a turn finds the home not cached yet, is spawned
    # from the server and outlives the turn; it never runs before the server starts.
    service.get(ctx).app = ctx
    home.warm_home()


@plugin.on("server_stop")
def forget_app(ctx):
    service.get(ctx).app = None


@plugin.tool(GET_AROUND_TOOL, GET_AROUND_SPEC, timeout_s=GET_AROUND_TIMEOUT_S)
async def get_around(ctx, **kw):
    # `from` is a Python keyword, hence **kw.
    service.get(ctx)
    return await places.get_around(
        ctx.http,
        kw.get("what", ""),
        kw.get("to", ""),
        kw.get("from", ""),
        kw.get("mode", ""),
        kw.get("when", ""),
        GET_AROUND_BUDGET_S,
        str(kw.get("open_now", False)).lower() in ("true", "1", "yes"),
        ctx.utterance,
    )
