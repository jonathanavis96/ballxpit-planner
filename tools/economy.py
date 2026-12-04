#!/usr/bin/env python3
"""BALL x PIT town economy: steady-state production in resources per hour, from the game data and the save.

    python3 tools/economy.py report     # the save's town: resources/h by source, harvest burst, abilities, values
    python3 tools/economy.py check      # model vs the 2 December measurements (idle gains, harvest summaries)
    python3 tools/economy.py values data/fixtures/*.json   # per-resource values, without and with a Market
    python3 tools/economy.py selftest   # Market floor checks (synthetic + fixtures)

Options: --save data/save.json, --lookahead N, --harvests-per-hour H, --value RES=V (repeatable, e.g. kStone=20,
xp=0.2), --market save|none|1|2|3 (the Market the value floor uses), --json (machine-readable report).

Everything below was read from the game's compiled code (data/raw/cpp2il: ISIL dump of Assembly-CSharp, and
GameAssembly.dll disassembled where the ISIL dump loses a switch); addresses are for the 2 December build.

Clock (WorldTimeMgr.Update / AddWorldSeconds). The town ticks whenever a save is loaded: every whole second in the
town scene and in 10-second steps during a run, so idle production runs during runs too. Each tick calls
BuildingInst.AddTaskSecs(secs) on every building. Offline catch-up (on load) passes isIdle: resource tiles still
regrow in full, other buildings only with an idle scale (Worker's Guild), so without it harvesters stop offline.

Resource tiles (AddTaskSecs, IsResource branch; HasActiveTask). While a tile holds less than its capacity
(GetResourceCapacity[lvl]) its timer runs; at GetTaskTgtSecs it gains exactly 1 unit and the timer restarts at 0.
A full tile's timer stops. GetTaskTgtSecs for wheat fields is RoundToInt((5 - lvl) * 60 / (1 + speed)), forests
and boulders the same shape (450/360/270 s and 600/480/360 s), where speed = GetSpeedImprovementAmtInRange():
the first house of the booster type for the tile's resource (wheat: Villa, wood: Campground, stone: Rocky Hill,
crystal: Unwalled Garden) if IsUpgradedHousingInRange (its resident has the house ability and the tile is in its
range), x its GetStatBonusAmt / 100 (25/35/45 % for the Villa). One booster per resource; they do not stack.

Harvesters (AddTaskSecs, IsIdleHarvester branch). Farm, Lumberyard and Stone Mine always; the resource houses
(Theater, Cozy Home, Single Family Home, Chiseled Dwelling) only while their resident HasHousingUpgrade
(IsResourceHousing). When the timer reaches GetTaskTgtSecs (TaskTgtSecs[UpgradeLvl]: Farm 360/300/240 s ...)
the harvester walks every building of its resource's tile types, and for each one that IsValidIdleHarvesterTgt
(holds at least 1) and IsInRange, calls tile.Harvest(UpgradeLvl + 1), which takes min(UpgradeLvl + 1, held). There
is no reservation or turn order between harvesters: whoever ticks first takes what the tile holds.
A house's UpgradeLvl follows its resident (BaseGridMgr.OnHousingBuilt: number of housing upgrades the resident has,
minus 1), so a tier-2 Cozy Home takes 2 per forest every TaskTgtSecs[1] = 480 s.

House abilities (CharMetaInst.ShouldGainHousingUpgrade). Tier 1 at stored level 3 (shown 4), tier 2 at stored 6
(shown 7), tier 3 at stored 8 (shown 9). The tier's numbers are the house's InstStatBonusAmt[tier - 1].

Steady state used here, per resource tile t with regrowth g (units/h) and harvesters h reaching it, each taking up
to s_h every T_h (draw d_h = s_h / T_h):
  - tile yield = min(g, sum d_h). If the harvesters can draw more than the tile regrows, they take all of the
    regrowth; otherwise each gets its full draw and the tile fills up and wastes the rest.
  - split (only for the per-source report; the total does not depend on it): every take empties what has grown
    since the previous take by anyone, so with independent timers each harvester's share is proportional to how
    often it takes (1 / T_h), capped at its draw, the excess going to the others (water-filling).
  - stock when a harvest starts: a drained tile (sum d_h >= g) holds what grew since the last take (sampled: the
    phase of the take cycle; the reach model: g / (2 sum 1/T_h)), at most its capacity. Any other tile grows at the
    net rate g - sum d_h from the previous harvest on: min(cap, (g - sum d_h) / harvests_per_hour) (PR #7, F1; until
    then it was assumed full, so a tile a weak harvester half drains counted its regrowth twice: Single Family Home
    wheat 24 + 13 per hour of 25).
  - a harvest's take from a drained tile is not extra (PR #7, F2): the harvesters would have taken it, so the burst
    drops it and the tile yields g in all. Its bounces still count for the path (an emptied forest or boulder is
    passed through).

Harvest burst. With harvest_model 'sim' (the default since 2 December) the harvest is simulated by
tools/harvest_sim.py through evaluate()'s `harvest` callback: what the launched workers really bounce on, collect,
build and mine, from tiles that hold what the idle model leaves in them (stock_params). With 'reach' (the old
proxy) workers collect what the tiles they reach hold (bouncing tiles with a side on the harvest area, wheat inside
it). A harvest is allowed again 600 world seconds after the last (BuildingMgr.GetHarvestRefreshLen; no per-day cap,
so at most 6 an hour); harvests_per_hour (layout.harvest_cadence measures it from the saves; default 0.5, the
2 December session ran 3 harvests in 6.5 hours of play) turns it into an hourly figure.

Value. One number per layout: sum over resources of rate x value, plus XP/h x value, plus build points per hour on
exposed scaffolds x value. Values are in gold equivalents and derived from the save (derive_values): a resource is
worth the hours of income it takes to earn one unit (1 / income per hour), times how much of the shopping list
(next upgrade of every building plus owned blueprints not built) the stock in hand does not cover (at least 0.1),
normalised so gold = 1. Market floor (market_floor): once the town owns a built Market, a resource it can sell is
worth at least what selling the next unit pays (market_price at the save's MarketResources x V[gold]), so surplus wheat, wood and stone count as gold
instead of falling to the surplus floor. XP, build points and stat points have no market; their defaults are
judgement calls (see DEFAULT_VALUES) and every value can be overridden. A goal (opts goal: build, stone or gold;
GOALS) multiplies the value of what the player is saving for by goal_weight (default 4) before overrides; balanced
leaves them.
Build first (site_min_bp > 0; layout.py's default 8): every scaffold and upgrade in progress should get at least
min(site_min_bp, points left) build points per simulated harvest; the score loses site_penalty per site x the share
it misses (site_shortfall), and layout.py rejects a final layout with a site short.
"""
import argparse
import json
import math
import struct
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
RES = ("kGold", "kWheat", "kWood", "kStone", "kGem")
RES_NAME = {"kGold": "gold", "kWheat": "wheat", "kWood": "wood", "kStone": "stone", "kGem": "crystal"}
HOUSE_TIER_LVLS = (3, 6, 8)   # stored character levels where a house ability gains a tier (shown 4, 7, 9)
WORKSTATION_FLAG = "IsIdleHarvester"

DEFAULT_OPTS = {
    "harvests_per_hour": 0.5,     # when the saves cannot measure it; 2 Dec: 3 harvests in 6.5 h of play (game max 6/h)
    "lookahead_levels": 0,        # value a house ability that is this many resident levels away or fewer ...
    "lookahead_discount": 0.5,    # ... at discount ** levels_away
    "planned_house_weight": 0.5,  # XP aura on a house whose resident is not unlocked yet (reserved blueprint)
    "bp_per_harvest": 8,          # build points an exposed scaffold gets in one harvest (2 Dec harvest 1: ~31 on 4)
    "fortress_bounces": 1,        # worker bounces on an Iron Fortress per harvest (+4 bp to scaffolds in range each)
    "surplus_floor": 0.1,         # value share of a resource the stock in hand already covers
    "harvest_model": "sim",       # 'sim': simulate the harvest (tools/harvest_sim.py); 'reach': the old reach proxy
    "harvest_runs": 12,           # simulated harvests per evaluation (launches spread by the aim mode, sampled stock)
    "scripted_runs": 8,           # ... in scripted aim (the helper's measured error, engine-rs's +-0.05 degree, x exact)
    "goal": "balanced",           # what the player is saving for (GOALS): its value is multiplied by goal_weight
    "goal_weight": 4.0,
    "site_min_bp": 0,             # build first: every build site needs min(this, points left) per simulated harvest
    "site_penalty": 500.0,        # ... gold equivalents per hour off per site, x the share of that it misses
    "unlock_site_weight": 5.0,    # a scaffold that unlocks a character: ALL its points in one harvest, penalty x this
    "dead_min_bounces": 0.25,     # resource-tile rule (tile_rule): a wheat field, forest or boulder no harvester in
    #                               range drains must get at least this many harvest bounces (wheat: touches) on
    #                               average, and one the town has a harvester for must be in a harvester's range ...
    "market": "save",             # Market for the value floor: 'save' (the save's own, built), 'none', or a shown
    #                               level 1-3 (what-if: as if the town owned one at that level)
    "market_sell_share": 1.0,     # share of the next unit's sell price the floor uses (a what-if; see Market below)
    "value_basis": "next",        # what the resource values weigh (derive_values): 'next' (the shopping list: the next
    #                               level of every building, owned blueprints not built) or 'plan' (the full plan:
    #                               every owned building maxed, every blueprint not owned built and raised; plan_values)
    "plan_p": 4,                  # plan values: the smooth max's power, a whole number (plan_values)
    "dead_penalty": 400.0,        # ... gold equivalents per hour off per tile out of range + x the bounce share missed
    #                               (200 until 3 Dec: the search traded the rule for a few points of production)
    "dead_min_hit": 0.875,        # ... and must be bounced (wheat: touched) in at least this share of the simulated
    #                               harvests (7 of 8 scripted, 11 of 12 human): an average alone passed 8 boulders in
    #                               a corner the workers never reached (harvest of 2 Dec 23:42: 34 stone, forecast 62).
    #                               A tile out of every harvester's range passes when it is bounced that reliably
    #                               (3 Dec: wheat that cannot fit round the Farms goes in the bounce path)
    "site_range_harvests": 2,     # a scaffold harvester (Farm, Lumberyard) covers its range for tile_rule once the
    #                               harvest finishes it within this many harvests (site_finish x this >= 1)
    # the reference layout rules of 3 Dec (all 0 here; layout.py's command line turns them on, see layout.RULE_DEFAULTS):
    "fort_site_penalty": 0.0,     # FORTRESS HUB: per build site (scaffold, upgrade in progress) out of the range of
    #                               the active Iron Fortress (its bounces give every site in range bonus points)
    "fort_hub_weight": 0.0,       # ... and x the value of the points the Fortress could still hand each site in its
    "fort_site_potential": 30.0,  # range beyond this harvest's, capped at this many a harvest (the median next site:
    #                               UpgradeTgt and NumScaffoldBounces of the game data both have median 30)
    "inert_bounce_penalty": 0.0,  # WALLS THAT EARN: per simulated bounce (per harvest, x harvests per hour) on a
    #                               building whose bounce does nothing (inert: not a resource tile, build site, staffed
    #                               Gold Mine, or active Haunted House / Monastery / Iron Fortress / launch-lane house)
    "site_job_penalty": 0.0,      # opt-in (site_jobless): gold equivalents per hour off per scaffold harvester the
    #                               harvest finishes within site_range_harvests that has nothing to harvest once built
    #                               (off by default: on the 01:22 save of 3 Dec every wheat tile but two was drained by
    #                               Farm #24 and a house, so a Farm #95 among them adds nothing; the model's own
    #                               site_future already pays what it would add)
}
# --goal: the value key a goal multiplies by goal_weight (balanced: the derived values as they are). build: build
# points (scaffolds and upgrades in progress), stone: stone (e.g. the 70-stone Iron Fortress), gold: gold (the other
# values are relative to gold, so this lowers everything else by the same factor).
# The player picks one before the search (2 Dec): build (construction first, the default), mixed (the
# derived values as they are), resources (resources first: gold and stone). stone, gold and balanced (= mixed) remain.
GOALS = {"build": ("bp",), "mixed": (), "resources": ("kGold", "kStone"), "balanced": (), "stone": ("kStone",),
         "gold": ("kGold",)}
GOAL_LABEL = {"build": "build points", "mixed": "gold equivalents", "resources": "gold + stone",
              "balanced": "gold equivalents", "stone": "stone", "gold": "gold"}
# Build first is the standing rule for every goal: each build site must get min(N, points left) build points per
# simulated harvest. build asks 8 (finish fast); the others ask 1 (every site reached, the rest traded by weight).
GOAL_SITE_MIN_BP = {"build": 8, "mixed": 1, "resources": 1, "balanced": 1, "stone": 1, "gold": 1}
# gold-equivalent values that the save cannot give (no market for them); resources come from derive_values
DEFAULT_VALUES = {
    "xp": 0.1,     # per XP point: at 0.1 a fully covered Veteran's Hut aura is worth about the town's wheat income
    "bp": 2.0,     # per build point on a scaffold or upgrade in progress
    "stat": 5.0,   # per stat point per hour (Captain's Quarters)
}


# ---------------------------------------------------------------- Market
# Market (kMarket, BuildingType 20): build 500 gold, max 1 per town, max level 3, blueprint from THE GORYxGRASSLANDS
# (kSavanna); upgrades 500 then 750 gold (data/buildings.json, native GetUpgradeCost). Level 1 "Unlocks the ability
# to exchange gold for other resources", levels 2-3 "Improve exchange rates" (bld_market_desc / _upgdesc). It
# trades kWheat, kWood and kStone both ways for gold (not crystal); the save keeps its state in MarketResources.
# Selling, read from the game's code on 3 Dec (data/raw/cpp2il ISIL, GameAssembly.dll constants, global-metadata.dat):
#  - MarketUI.MyUpdate: while Shift is held (KeyCode 304/303) SetMultiplier(100): the quantity buttons 1, 5, 10, 25,
#    100 become 100, 500, 1,000, 2,500, 10,000 (there is no 5,000 order: that is two of 2,500).
#  - MarketUI.SelectItem (a sell item): needs the whole quantity in stock (GetNumResources >= TgtQuantity), pays
#    GetSellCost(rt) x quantity in gold (ONE price for the whole order, the price before it), then
#    MetaSaveData.MarketResources[rt] += quantity (a purchase subtracts it).
#  - BuildingUtl.GetSellCost (0x1806fd430): base = RoundToInt((BuildingMgr.MarketLvl x 0.05 + 0.1) x SellCosts[rt]),
#    MarketLvl = the Market's UpgradeLvl (the save's upgrade_lvl: shown level - 1), SellCosts = the static int[5]
#    BuildingUtl's .cctor fills by InitializeArray = [gold 1, wheat 20, wood 50, stone 200, gem 1]
#    (global-metadata.dat 0x7fcee4). With m = MarketResources[rt] > 1 the price is
#    max(1, RoundToInt((1 - 0.01 x Math.Log(m, 1.1)) x base)): about 1 % less per 10 % more sold.
#  - BuildingMgr.PassDay: every day MarketResources[i] /= 2 (rounded toward 0): the price recovers by halving.
# So at level 3 stone sells for 40 with nothing sold lately (Matzel's 10,000 for 400,000 is one such order), 7
# after 2,500, 1 after 10,000; 10,000 sold takes 13 days (a day passes per run) to halve back to 1, which is the
# "full reset in 13 runs" players report [G-Zarcos]. Selling 5,000 as two Shift orders of 2,500 pays 100,000 + 17,500
# (40 then 7 a unit). MARKET_BUY below is still the wiki's (GetBuyCost not read yet).
MARKET_TYPE = "kMarket"
MARKET_SELL_COSTS = {"kGold": 1, "kWheat": 20, "kWood": 50, "kStone": 200, "kGem": 1}  # BuildingUtl SellCosts
MARKET_SELLABLE = ("kWheat", "kWood", "kStone")  # what the floor raises (gold is gold; the Market trades no crystal)
MARKET_SHIFT = 100                               # MarketUI: the quantity multiplier while Shift is held
MARKET_BUY = {"kWheat": 18, "kWood": 45, "kStone": 180}  # gold per unit bought (not used by the floor)
MARKET_MAX_LVL = 3


def market_level(save, opts=None):
    """Shown level (1-3) of the Market the value floor uses, or None. opts market: 'save' (the save's own Market,
    if built: any state but kScaffold), 'none', or a shown level 1-3 (what-if)."""
    m = opts_with(opts)["market"]
    if m in (None, "none", 0, "0"):
        return None
    if m != "save":
        lv = int(m)
        if not 1 <= lv <= MARKET_MAX_LVL:
            raise ValueError(f"market level {m}: 1-{MARKET_MAX_LVL}, 'save' or 'none'")
        return lv
    lv = [b.get("upgrade_lvl", 0) + 1 for b in save.get("buildings", [])
          if b["type"] == MARKET_TYPE and b.get("state") != "kScaffold"]
    return max(lv) if lv else None


def _f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


_LOG_BASE = _f32(1.1)  # GetSellCost passes the float 1.1 to Math.Log(double, double)


def market_price(rt, lvl, sold=0):
    """Gold one unit of rt sells for (BuildingUtl.GetSellCost) at a Market of shown level lvl when MarketResources[rt]
    = sold: float32 arithmetic and Mathf.RoundToInt (round half to even) as the game does it."""
    base = round(_f32(_f32(_f32(0.05) * (lvl - 1) + _f32(0.1)) * MARKET_SELL_COSTS[rt]))
    if sold <= 1:
        return base
    f = _f32(_f32(1.0) - _f32(_f32(math.log(sold) / math.log(_LOG_BASE)) * _f32(0.01)))
    return max(1, round(_f32(f * base)))


def market_order(rt, lvl, sold, qty):
    """One sale of qty units (MarketUI.SelectItem): (gold paid, MarketResources[rt] after it)."""
    return market_price(rt, lvl, sold) * qty, sold + qty


def market_day(sold):
    """MarketResources after one day passes (BuildingMgr.PassDay: halved, rounded toward 0)."""
    return int(sold / 2)


def market_sell(lvl, opts=None, sold=None):
    """{resource: gold the next unit sells for} at a Market of shown level lvl with MarketResources `sold` ({resource:
    units}, the save's market_resources; default none sold), x market_sell_share (None: no Market, {})."""
    if lvl is None:
        return {}
    k = opts_with(opts)["market_sell_share"]
    sold = sold or {}
    return {r: market_price(r, lvl, sold.get(r, 0)) * k for r in MARKET_SELLABLE}


def market_floor(V, sell):
    """Raise each sellable resource's value to what selling it pays in gold-equivalents (price x V[gold]); returns
    {resource: floor} for the resources the floor raised."""
    raised = {}
    for r, p in sell.items():
        f = p * V["kGold"]
        if V.get(r, 0.0) < f:
            V[r] = f
            raised[r] = f
    return raised


def opts_with(o=None):
    out = dict(DEFAULT_OPTS)
    out.update(o or {})
    return out


# ---------------------------------------------------------------- abilities


def char_levels(save):
    """{char type: stored level} for unlocked characters."""
    return {c["type"]: c["lvl"] for c in save["chars"] if c.get("unlocked")}


def tier_of(lvl):
    return sum(1 for t in HOUSE_TIER_LVLS if lvl is not None and lvl >= t)


def house_ability(t, save, opts):
    """(weight, tier, info) of the house ability of type t. weight 1 when active, discount ** levels_away when
    lookahead covers it (valued at tier 1), else 0. info: {char, lvl (stored), tier, away}."""
    ch = B[t].get("houses_char")
    if not ch:
        return 0.0, 0, None
    lv = char_levels(save).get(ch)
    tier = tier_of(lv)
    away = 0 if tier else HOUSE_TIER_LVLS[0] - (lv if lv is not None else 0)
    info = {"char": ch, "lvl": lv, "tier": tier, "away": away, "unlocked": lv is not None}
    if tier:
        return 1.0, tier, info
    if lv is not None and away <= opts["lookahead_levels"]:
        return opts["lookahead_discount"] ** away, 1, info
    return 0.0, 0, info


def _nat(t):
    return B[t].get("native") or {}


def _at(v, i):
    if isinstance(v, list):
        return v[min(i, len(v) - 1)]
    return v


# ---------------------------------------------------------------- model


def building_model(b, save, opts, roles, workers):
    """Plain-data parameters of one building (b: object with type, lvl, state, planned, id)."""
    t = b.type
    ro = roles(t)
    n = _nat(t)
    out = {}
    if "resource" in ro:
        out["tile"] = (ro["resource"], _at(n.get("TaskTgtSecs"), b.lvl), _at(n.get("GetResourceCapacity"), b.lvl))
    w_house, tier, info = house_ability(t, save, opts)
    out["house"] = info
    if "harvest" in ro:
        res, kind = ro["harvest"]
        if kind == "workstation":
            w = 1.0 if (b.planned or workers.get(b.id)) else 0.0
            lvl = b.lvl
            if not w and b.state == "kScaffold":
                # a scaffold harvests nothing until built; then the player staffs it, as a planned one (site_future)
                out["harv_built"] = (res, lvl + 1, _at(n.get("TaskTgtSecs"), lvl), 1.0)
        else:
            w, lvl = w_house, max(tier - 1, 0)
        out["harv"] = (res, lvl + 1, _at(n.get("TaskTgtSecs"), lvl), w)
    if "regrow" in ro:
        out["boost"] = (ro["regrow"], _at(n.get("InstStatBonusAmt"), max(tier - 1, 0)) / 100.0, w_house)
    aura = ro.get("aura")
    if aura == "house":
        out["xp_aura"] = (_at(n.get("InstStatBonusAmt"), max(tier - 1, 0)) / 100.0, w_house)
    elif aura in ("stat", "any", "scaffold"):
        out["aura_w"] = w_house
    if ro.get("launch"):
        out["launch_w"] = w_house
    if aura == "scaffold" and w_house >= 1 and b.state != "kScaffold":
        out["fort_bonus"] = _at(n.get("InstStatBonusAmt"), max(tier - 1, 0))  # as harvest_sim's 'fort' effect
    staffed = b.planned or workers.get(b.id) or (opts.get("staff") or {}).get(b.id)
    effect = ("tile" in out or needs_bp(b) or (t == "kGoldMine" and staffed)
              or (t in ("kHauntedHouse", "kMonastery", "kBrickHouse") and w_house >= 1)
              or (ro.get("launch") and w_house > 0))
    out["inert"] = not effect
    return out


def bp_left(b, save_b):
    """Build points this building still needs (scaffold or upgrade in progress), else 0."""
    if b.state == "kScaffold":
        # BuildingInst.GetUpgradeTgt 0x1804B26C0: a scaffold needs BuildingInfo.NumScaffoldBounces, or 5 when the
        # asset leaves it 0 (the Road Keeper, workstations, resource plots)
        need = (save_b or {}).get("scaffold_bounces_needed") or B[b.type].get("num_scaffold_bounces") or 5
    elif b.state == "kUpgrading":
        need = _at(_nat(b.type).get("UpgradeTgt"), b.lvl) or 0
    else:
        return 0
    have = (save_b or {}).get("upgrade_pts", 0) if save_b and save_b.get("state") == b.state else 0
    return max(need - have, 0)


def needs_bp(b):
    return b.state in ("kScaffold", "kUpgrading")


def unlocks_char(b):
    """A scaffold whose building houses a character (B[type].houses_char, kHousing): building it unlocks him."""
    return b.state == "kScaffold" and bool(B[b.type].get("houses_char")) and B[b.type].get("cat") == "kHousing"


def build_model(L, save, opts, roles, src):
    """Everything evaluate() needs about layout L, index-aligned with L. src: [(i, kind)] in layout.py's order
    (kind: ws, house, regrow, aura_house, aura_stat, aura_any, aura_scaffold)."""
    opts = opts_with(opts)
    workers = {sb["id"]: sb.get("worker_char") for sb in save["buildings"]}
    by_id = {sb["id"]: sb for sb in save["buildings"]}
    unlocked = char_levels(save)
    st = save.get("stats") or {}
    hours = (st.get("PlayTime") or 0) / 3600.0
    kills_h = (st.get("NumKills") or 0) / hours if hours else 0.0
    xp_char_h = kills_h / max(len(unlocked), 1)  # 1 XP per kill (2 Dec: 59 kills -> +59 XP), shared over characters
    bm = [building_model(b, save, opts, roles, workers) for b in L]
    xp_rate = []
    for b, m in zip(L, bm):
        info = m["house"]
        if info is None or B[b.type].get("cat") != "kHousing":
            xp_rate.append(0.0)
        else:
            xp_rate.append(xp_char_h * (1.0 if info["unlocked"] else opts["planned_house_weight"]))
    bp = [min(bp_left(b, by_id.get(b.id)), opts["bp_per_harvest"]) if needs_bp(b) else 0 for b in L]
    # Character unlocks come first (2 Dec): a scaffold of a house that brings a character (houses_char,
    # kHousing) must get every point it still needs in ONE harvest, at unlock_site_weight x the site penalty.
    unlock = [unlocks_char(b) for b in L]
    site_req = [(bp_left(b, by_id.get(b.id)) if u else min(bp_left(b, by_id.get(b.id)), opts["site_min_bp"]))
                if needs_bp(b) and opts["site_min_bp"] else 0 for b, u in zip(L, unlock)]
    site_w = [opts["unlock_site_weight"] if u else 1.0 for u in unlock]
    left = [bp_left(b, by_id.get(b.id)) if needs_bp(b) else 0 for b in L]
    tiles = [i for i, m in enumerate(bm) if "tile" in m]
    return {"n": len(L), "b": bm, "tiles": tiles, "src": src, "xp_rate": xp_rate, "bp": bp, "site_req": site_req, "site_w": site_w,
            "bp_mask": sum(1 << i for i, v in enumerate(bp) if v), "opts": opts, "xp_char_h": xp_char_h,
            "fortress_bp": 4 * opts["fortress_bounces"], "bp_left": left}


def site_finish(M, i, hv, reached=0):
    """Share (0..1) of the build points site i still needs that one harvest gives it: the simulated harvest's bp_by
    (hv), or without one bp_per_harvest when the harvest area reaches it. 1 when it needs none."""
    left = M["bp_left"][i]
    if left <= 0:
        return 1.0
    got = hv["bp_by"][i] if hv is not None else (M["bp"][i] if reached >> i & 1 else 0.0)
    return min(1.0, got / left)


def site_harvesters(M, active, hv, reached=0):
    """[(k, hitmask, finish)] for the scaffold harvesters of this stage (a Farm or Lumberyard scaffold: harv_built),
    finish = site_finish."""
    bm, src = M["b"], M["src"]
    out = []
    for k, h in active:
        i, kind = src[k]
        if kind == "ws" and "harv_built" in bm[i]:
            out.append((k, h, site_finish(M, i, hv, reached)))
    return out


def site_future(M, active, built, tile_gd, hv, reached=0, per=None):
    """Build sites placed for their job once built (3 Dec: Farm #95 finished in a corner with no wheat round
    it; "surely it should finish building next to placed wheat, as we don't know when the player will recalculate"):
    {resource: units per hour} a scaffold harvester adds once built (the tiles of its resource in its range: what it
    takes on top of the harvesters there now, at most their regrowth), weighted by site_finish (the share of its
    remaining build points this harvest gives: 1 when one harvest finishes it, 0 when the harvest never reaches it).
    tile_gd: {tile: (regrowth per hour, draw per hour of the harvesters there now)} from evaluate. per: a dict to fill
    with {layout index: units per hour it adds once built, unweighted} per scaffold harvester."""
    bm, src = M["b"], M["src"]
    out = dict.fromkeys(RES, 0.0)
    extra = {}
    for k, h, fw in site_harvesters(M, active, hv, reached):
        if per is not None:
            per[src[k][0]] = 0.0
        if fw <= 0 and per is None:
            continue
        hres, s, secs, hw = bm[src[k][0]]["harv_built"]
        if not secs:
            continue
        d = hw * s * 3600.0 / secs
        m = h & built
        while m:
            lb = m & -m
            t = lb.bit_length() - 1
            m ^= lb
            gd = tile_gd.get(t)
            if gd is None or bm[t]["tile"][0] != hres:
                continue
            g, draw = gd
            draw += extra.get(t, 0.0)
            add = min(g, draw + d) - min(g, draw)
            if fw > 0:
                out[hres] += fw * add
            if per is not None:
                per[src[k][0]] += add
            if fw > 0:
                extra[t] = extra.get(t, 0.0) + d
    return out


def fortress_hub(M, active, built, hv):
    """FORTRESS HUB (3 Dec: "a main wall early on the launch path and every scaffold and queued upgrade sits
    within its range"): (potential, out) for the active Iron Fortress of this stage. out: the build sites (scaffolds,
    upgrades in progress) built in the stage outside its range. potential: build points per harvest the Fortress could
    still hand the sites in its range beyond what this harvest gives them: per site min(its bounces x bonus,
    the points the site still needs; until 3 Dec the flat fort_site_potential) - the site's own points this harvest (a site takes nothing past its target, so tonight's small
    sites waste most of a busy Fortress's points; the next site in range would not). (0, []) without a simulated
    harvest or an active Fortress."""
    if hv is None:
        return 0.0, []
    bm, src = M["b"], M["src"]
    for k, h in active:
        i, kind = src[k]
        bonus = bm[i].get("fort_bonus")
        if kind != "aura_scaffold" or not bonus:
            continue
        give = hv["bounces"][i] * bonus
        pot, out = 0.0, []
        for j, left in enumerate(M["bp_left"]):
            if left <= 0 or j == i or not built >> j & 1:
                continue
            if h >> j & 1:
                # 3 Dec: a site takes no more than it still needs (left), not the flat fort_site_potential
                pot += max(0.0, min(give, left) - hv["bp_by"][j])
            else:
                out.append(j)
        return pot, out
    return 0.0, []


def earning_fortress(M, active, built):
    """The layout index of the active Iron Fortress of this stage when a build site (scaffold, upgrade in progress)
    is in its range, else None: a worker held bouncing on it earns its bonus for every site there with no bounce limit
    (3 Dec: "a pocket that earns is allowed and should be sought")."""
    bm, src = M["b"], M["src"]
    for k, h in active:
        i, kind = src[k]
        if kind == "aura_scaffold" and bm[i].get("fort_bonus"):
            if any(left > 0 and j != i and built >> j & 1 and h >> j & 1 for j, left in enumerate(M["bp_left"])):
                return i
            return None
    return None


def fortress_idle(M, active, built, hv):
    """The active Iron Fortress's bounces per harvest that give no build point (3 Dec: "it burns up
    until the site is being built with the number of hits required and then it stops"): a bounce gives +bonus to every
    site in its range that still needs points, so it earns for max over those sites of left / bonus bounces and the
    rest are idle; with no site in range every bounce is idle. An estimate from the harvest's means (direct bounces on
    a site are not taken off: it errs towards fewer idle bounces). (layout index, idle bounces) or None. As engine-rs
    economy::fortress_idle."""
    if hv is None:
        return None
    bm, src = M["b"], M["src"]
    for k, h in active:
        i, kind = src[k]
        bonus = bm[i].get("fort_bonus")
        if kind != "aura_scaffold" or not bonus:
            continue
        useful = 0.0
        for j, left in enumerate(M["bp_left"]):
            if left > 0 and j != i and built >> j & 1 and h >> j & 1:
                useful = max(useful, left / bonus)
        return i, max(0.0, hv["bounces"][i] - useful)
    return None


def inert_bounces(M, built, hv, active=()):
    """WALLS THAT EARN (3 Dec: inside the bounce zone, walls with a bounce effect; inert buildings such as
    the Guild Hall, Adventurer's Guild, Necromancer and trophies outside it): the simulated harvest's mean bounces per
    harvest on the inert buildings built in this stage (building_model 'inert'), and the active Iron Fortress's idle
    ones (fortress_idle: no site in its range, or every one finished; active: the stage's sources and target masks);
    0 without one."""
    if hv is None:
        return 0.0
    s = 0.0
    for i, m in enumerate(M["b"]):
        if m.get("inert") and built >> i & 1:
            s += hv["bounces"][i]
    fi = fortress_idle(M, active, built, hv)
    if fi is not None and built >> fi[0] & 1:
        s += fi[1]
    return s


def site_jobless(M, active, built, info, reached=0):
    """The scaffold harvesters the harvest finishes within site_range_harvests that have nothing to harvest once
    built (site_future adds 0 for them): [layout index]. info: evaluate()'s (its harvest and per-tile regrowth)."""
    nh = M["opts"].get("site_range_harvests", 0)
    hv = info.get("harvest")
    per = {}
    site_future(M, active, built, info["tile_gd"], hv, reached, per)
    fin = {M["src"][k][0]: fw for k, _, fw in site_harvesters(M, active, hv, reached)}
    return [i for i, add in per.items() if add <= 1e-12 and nh and fin[i] * nh >= 1.0 - 1e-9]


def site_job_penalty(M, active, built, info, reached=0):
    """site_job_penalty x len(site_jobless) (0 when the option is 0, the default)."""
    w = M["opts"].get("site_job_penalty", 0.0)
    return w * len(site_jobless(M, active, built, info, reached)) if w else 0.0


def _regrow_per_h(tts0, bonus, w):
    """Units per hour a tile regrows with its base timer tts0 (s), a booster of `bonus` at weight w."""
    if not tts0 or tts0 <= 0:
        return 0.0
    g0 = 3600.0 / tts0
    if w <= 0 or bonus <= 0:
        return g0
    g1 = 3600.0 / max(round(tts0 / (1.0 + bonus)), 1)
    return g0 + w * (g1 - g0)


def evaluate(M, active, reached, built, V=None, detail=False, harvest=None):
    """Rates and value of one stage.
    active: [(k, hitmask)] for the sources built in this stage (k indexes M['src']); hitmask = target building
            indices in range (already restricted to built targets where the source's pool is),
    reached: bitmask of buildings the harvest workers reach, built: bitmask of buildings counted in this stage.
    harvest: with opts harvest_model 'sim' (the default), a function(stock_params) -> {'collected': {res: units},
            'bp': build points, 'gold': gold} per harvest (layout.py runs tools/harvest_sim.py); stock_params is
            {tile index: (capacity, regrowth per hour, takes per hour of the idle harvesters that drain it, else
            0)}. Then `reached`, bp_per_harvest and the Iron Fortress constant are not used: the simulated harvest
            gives the burst, the build points and the Gold Mine gold. Without it a 'sim' stage has no harvest.
    Returns (value, info): info has 'hourly' and 'burst' per resource, 'xp_h', 'gold_h' (Mansion), 'stat',
    'bp_h', 'harvest' (the simulated harvest or None), 'site_h' (site_future: what scaffold harvesters add once built,
    weighted, in the value but not in 'hourly') and, with detail, per-tile and per-source breakdowns.
    value is None when V is None."""
    bm, src = M["b"], M["src"]
    hph = M["opts"]["harvests_per_hour"]
    sim = M["opts"].get("harvest_model", "sim") == "sim"
    stock_params = {} if sim else None
    hourly = dict.fromkeys(RES, 0.0)
    burst = dict.fromkeys(RES, 0.0)
    harv = [(k, h) for k, h in active if src[k][1] in ("ws", "house")]
    boost = [(k, h) for k, h in active if src[k][1] == "regrow"]
    per_src = {} if detail else None
    per_tile = [] if detail else None
    drained = []
    tile_gd = {}
    for t in M["tiles"]:
        if not built >> t & 1:
            continue
        res, tts0, cap = bm[t]["tile"]
        bonus = w = 0.0
        for k, h in boost:
            if h >> t & 1:
                bres, bb, bw = bm[src[k][0]]["boost"]
                if bres == res and bw > 0 and bb * bw > bonus * w:
                    bonus, w = bb, bw
        g = _regrow_per_h(tts0, bonus, w)
        draw = freq = 0.0
        takers = []
        for k, h in harv:
            if h >> t & 1:
                hres, s, secs, hw = bm[src[k][0]]["harv"]
                if hres == res and hw > 0 and secs:
                    d, f = hw * s * 3600.0 / secs, hw * 3600.0 / secs
                    draw += d
                    freq += f
                    if detail:
                        takers.append((k, d, f))
        y = draw if draw < g else g
        tile_gd[t] = (g, draw)
        hourly[res] += y
        if draw >= g:  # drained: a harvest take is what the harvesters would have taken (F2), not extra
            drained.append(t)
        # F1: a tile its harvesters do not drain grows at g - draw from the previous harvest on, at most to cap
        top = min(cap, (g - draw) / hph) if draw < g and hph > 0 else cap
        if sim:
            stock_params[t] = (top, g, freq if draw >= g else 0.0)
            stock = 0.0
        elif reached >> t & 1:
            stock = top if draw < g else min(cap, g / (2.0 * freq))
            if draw < g:
                burst[res] += stock
        else:
            stock = 0.0
        if detail:
            for k, share in _split(takers, y).items():
                per_src[k] = per_src.get(k, 0.0) + share
            per_tile.append({"i": t, "res": res, "regrow_h": g, "draw_h": draw, "freq_h": freq, "yield_h": y, "cap": cap,
                             "stock_cap": top,
                             "boost": bonus * w, "reached": bool(reached >> t & 1), "stock": stock,
                             "takers": [k for k, _, _ in takers]})
    xp_h = gold_h = stat = 0.0
    bp_h = 0.0
    for k, h in active:
        i, kind = src[k]
        if kind == "aura_house":
            bonus, w = bm[i]["xp_aura"]
            if w > 0:
                s = 0.0
                m = h
                while m:
                    lb = m & -m
                    s += M["xp_rate"][lb.bit_length() - 1]
                    m ^= lb
                xp_h += w * bonus * s
        elif kind == "aura_any":
            gold_h += bm[i]["aura_w"] * 60.0 * h.bit_count()
        elif kind == "aura_stat":
            stat += bm[i]["aura_w"] * h.bit_count()
        elif kind == "aura_scaffold" and not sim:
            bp_h += bm[i]["aura_w"] * M["fortress_bp"] * (h & M["bp_mask"]).bit_count() * hph
    hourly["kGold"] += gold_h
    hv = None
    if sim:
        if harvest is not None:
            hv = harvest(stock_params)
            for r, u in hv["collected"].items():
                burst[r] += u
            took = hv.get("took")
            if took:
                for t in drained:
                    if took[t]:
                        burst[bm[t]["tile"][0]] -= took[t]
            burst["kGold"] += hv["gold"]
            bp_h += hv["bp"] * hph
    else:
        m = reached & built & M["bp_mask"]
        while m:
            lb = m & -m
            bp_h += M["bp"][lb.bit_length() - 1] * hph
            m ^= lb
    site_h = site_future(M, active, built, tile_gd, hv, reached)
    info = {"hourly": hourly, "burst": burst, "xp_h": xp_h, "gold_h": gold_h, "stat": stat, "bp_h": bp_h,
            "harvest": hv, "site_h": site_h, "tile_gd": tile_gd}
    if detail:
        info["per_src"], info["per_tile"] = per_src, per_tile
    if V is None:
        return None, info
    val = 0.0
    for r in RES:
        val += V.get(r, 0.0) * (hourly[r] + burst[r] * hph)
    val += V["xp"] * xp_h + V["stat"] * stat + V["bp"] * bp_h
    for r in RES:
        val += V.get(r, 0.0) * site_h[r]
    return val, info


def site_shortfall(M, built, hv):
    """Build first (opts site_min_bp > 0): (shortfall, sites short) of one stage's simulated harvest hv. Every build
    site built in the stage (a scaffold or an upgrade in progress) should get site_req = min(site_min_bp, points it
    still needs) build points per harvest; shortfall = the sum over sites of the share of that it misses (0..1 each),
    sites short = how many miss any of it. A character-unlock site (site_req = every point it needs) counts site_w
    (unlock_site_weight) times."""
    if not hv:
        return 0.0, 0
    short, n = 0.0, 0
    for i, req in enumerate(M["site_req"]):
        if req and built >> i & 1:
            got = hv["bp_by"][i]
            if got < req:
                short += M["site_w"][i] * (req - got) / req
                n += 1
    return short, n


DEAD_RES = ("kWheat", "kWood", "kStone")


def tile_rule(M, active, built, hv, reached=0):
    """The resource-tile rule (2 Dec 20:45, checked against the yields: PR #7) for every wheat field, forest
    and boulder built in this stage:
      - range: when the stage has a harvester of the tile's resource (a staffed Farm / Lumberyard / Stone Mine, a
        house whose ability harvests it, weight > 0), the tile must be in range of one: in range a harvester takes
        from it every few minutes, so it yields its whole regrowth; bounced only, it sits full between harvests and
        yields at most cap x harvests per hour (wheat l2: 13 of 20-25 per hour, forest l2: 9.4 of 13.3);
      - bounce: unless the harvesters in its range drain it (their draw >= its regrowth), the simulated harvest hv
        must bounce on it (wheat: touch it) at least dead_min_bounces times on average and in at least dead_min_hit
        of its runs (when hv has the runs' hit shares); without a simulated harvest
        (the reach model) it must border the harvest area (`reached`). A drained tile needs no bounce: the harvest
        would only take what the harvester takes anyway;
      - in the bounce path (3 Dec: wheat that cannot fit round the Farms goes where the workers bounce): a
        tile out of every harvester's range passes when hv bounces it at least dead_min_bounces on average and in at
        least dead_min_hit of the runs (in range it still yields more: the score's production);
      - a scaffold harvester (a Farm or Lumberyard scaffold, site_harvesters) counts as a harvester of its range, for
        the range and the drain, once this harvest finishes it within site_range_harvests (2) harvests.
    active: [(k, hitmask)] as evaluate(). Returns [(t, range_ok, needs_bounce, bounces or None, share)] for every such
    tile, share = 1 if out of range + the share of dead_min_bounces it misses when it needs a bounce (0: it is fine)."""
    thr = M["opts"]["dead_min_bounces"]
    thr_hit = M["opts"].get("dead_min_hit", 0.0)
    bm, src = M["b"], M["src"]
    harv = []
    have = set()
    for k, h in active:
        if src[k][1] in ("ws", "house"):
            hres, _, secs, hw = bm[src[k][0]]["harv"]
            if hw > 0 and secs:
                harv.append((k, h, "harv"))
                have.add(hres)
    nh = M["opts"].get("site_range_harvests", 0)
    if nh:
        for k, h, fw in site_harvesters(M, active, hv, reached):
            hres, _, secs, _ = bm[src[k][0]]["harv_built"]
            if secs and fw * nh >= 1.0 - 1e-9:
                harv.append((k, h, "harv_built"))
                have.add(hres)
    boost = [(k, h) for k, h in active if src[k][1] == "regrow"]
    out = []
    for t in M["tiles"]:
        if not built >> t & 1:
            continue
        res, tts0, _ = bm[t]["tile"]
        if res not in DEAD_RES:
            continue
        bonus = w = 0.0
        for k, h in boost:
            if h >> t & 1:
                bres, bb, bw = bm[src[k][0]]["boost"]
                if bres == res and bw > 0 and bb * bw > bonus * w:
                    bonus, w = bb, bw
        g = _regrow_per_h(tts0, bonus, w)
        draw = 0.0
        inr = False
        for k, h, key in harv:
            if h >> t & 1:
                hres, s, secs, hw = bm[src[k][0]][key]
                if hres == res:
                    inr = True
                    draw += hw * s * 3600.0 / secs
        range_ok = inr or res not in have
        need = draw < g
        share = 0.0 if range_ok else 1.0
        b = None
        if hv is not None:
            b = hv["bounces"][t]
            if need and b < thr:
                share += (thr - b) / thr
            hit = hv.get("hit")
            if need and thr_hit and hit is not None and hit[t] < thr_hit:  # a step: hit just below still costs
                share += 0.5 + 0.5 * (thr_hit - hit[t]) / thr_hit
        elif need and not reached >> t & 1:
            share += 1.0
        if not range_ok and b is not None and b >= thr and (not thr_hit or hv.get("hit") is None
                                                            or hv["hit"][t] >= thr_hit):
            range_ok = True  # in the bounce path: bounced reliably (3 Dec)
            share -= 1.0
        out.append((t, range_ok, need, b, share))
    return out


def dead_tiles(M, active, built, hv, reached=0):
    """The tiles that break tile_rule: [(tile index, share)] (share: 1 per tile out of its harvesters' range + the
    share of the bounces it misses)."""
    return [(t, sh) for t, _, _, _, sh in tile_rule(M, active, built, hv, reached) if sh > 0]


def dead_penalty(M, active, built, hv, reached=0):
    """dead_penalty x the summed shares of dead_tiles (0 when dead_penalty is 0)."""
    w = M["opts"]["dead_penalty"]
    if not w:
        return 0.0
    s = 0.0
    for _, share in dead_tiles(M, active, built, hv, reached):
        s += share
    return w * s


def _split(takers, y):
    """Share of a tile's yield y per harvester: proportional to take frequency, capped at each one's draw."""
    out = {}
    left = list(takers)
    while left and y > 1e-12:
        f = sum(t[2] for t in left)
        over = [t for t in left if y * t[2] / f >= t[1]]
        if not over:
            for k, _, fk in left:
                out[k] = out.get(k, 0.0) + y * fk / f
            return out
        for k, d, _ in over:
            out[k] = out.get(k, 0.0) + d
            y -= d
        left = [t for t in left if t not in over]
    return out


def rates_per_hour(info, hph):
    """{resource: hourly + burst x harvests per hour}."""
    return {r: info["hourly"][r] + info["burst"][r] * hph for r in RES}


# ---------------------------------------------------------------- values


def shopping_list(save):
    """Resources the next purchases need: the next upgrade of every building that can be upgraded now, plus the
    build cost of owned blueprints not built yet."""
    import upgrades_available
    need = dict.fromkeys(RES, 0)
    rows = upgrades_available.classify(save, B)
    for key in ("afford", "short"):
        for r in rows[key]:
            for k, v in r["cost"].items():
                need[k] = need.get(k, 0) + v
    built = {b["type"] for b in save["buildings"]}
    items = [r["label"] for key in ("afford", "short") for r in rows[key]]
    for bp in save["blueprints"]:
        t = bp["type"]
        if bp.get("has") and t in B and t not in built:
            for k, v in (B[t].get("build_cost") or {}).items():
                need[k] = need.get(k, 0) + v
            items.append(f"build {B[t]['name']}")
    return need, items


PLAN_RES = ("kGold", "kWheat", "kWood", "kStone")
PLAN_OWNED_CAP = 30            # levels counted for an owned building (to its max: every one tops out well below)
PLAN_BLUEPRINT_LEVELS = 10     # ... and for a blueprint not owned yet (built, then raised this many levels at most)


def plan_demand(save):
    """{resource: amount} the full plan needs (3 Dec: value a resource by what it unlocks): every owned
    building raised to its max level, and every blueprint the save does not own yet (in the game) built and raised
    PLAN_BLUEPRINT_LEVELS levels (or to its max). Upgrade costs as upgrades_available.next_cost reads them."""
    import upgrades_available as U
    d = dict.fromkeys(PLAN_RES, 0.0)

    def ups(bdef, lvl, cap):
        while lvl < cap and U.can_upgrade(bdef, lvl):
            for k, v in U.next_cost(bdef, lvl).items():
                if k in d:
                    d[k] += v
            lvl += 1
    for b in save["buildings"]:
        if b["type"] in B:
            ups(B[b["type"]], b["upgrade_lvl"], PLAN_OWNED_CAP)
    for bp in save["blueprints"]:
        t = bp["type"]
        if bp.get("has") or t not in B or not B[t].get("in_game"):
            continue
        for k, v in (B[t].get("build_cost") or {}).items():
            if k in d:
                d[k] += v
        ups(B[t], 0, PLAN_BLUEPRINT_LEVELS)
    return d


def plan_hours(demand, stock, income, net_cost=None):
    """(hours until the full plan, {resource: hours it holds the plan up}): each resource's cover time is
    max(demand - stock + net_cost, 0) / income (inf when it has no income and is short), the plan's time their max."""
    nc = net_cost or {}
    hs = {}
    for r in PLAN_RES:
        left = max(demand[r] - stock.get(r, 0.0) + nc.get(r, 0.0), 0.0)
        hs[r] = left / income[r] if income.get(r, 0.0) > 0 else (math.inf if left > 0 else 0.0)
    return max(hs.values()), hs


def _ipow(x, n):
    """x ** n for a whole n >= 0 by repeated multiplication (bit-identical in engine-rs, native and wasm)."""
    out = 1.0
    for _ in range(n):
        out *= x
    return out


def plan_values(demand, stock, income, p):
    """Needs-based values (a shadow price, smoothed): what one more unit of each resource takes off the time until
    the full plan. With the plan's time the p-norm of the resources' cover times h_r (plan_hours), d T / d stock_r is
    proportional to (h_r / T_max)^(p-1) / income_r (the common factor cancels in derive_values' rescale). The
    bottleneck's weight is 1; a resource the plan needs less of than stock and income cover by then weighs
    (its hours / T_max)^(p-1), near 0 for p 4 (surplus counts for almost nothing). p: a whole number >= 1 (1: every
    short resource by its hours of income alone). None when no resource holds the plan up (nothing left to buy) or
    one is short with no income. Returns ({resource: weight / income}, {resource: weight}, T_max)."""
    T, hs = plan_hours(demand, stock, income)
    if not T or math.isinf(T):
        return None, None, T
    n = max(int(p) - 1, 0)
    w = {r: _ipow(hs[r] / T, n) for r in PLAN_RES}
    lam = {r: (w[r] / income[r] if income.get(r, 0.0) > 0 else 0.0) for r in PLAN_RES}
    return lam, w, T


def derive_values(save, rates, opts=None, overrides=None):
    """Gold-equivalent value per unit of each resource, and the table that explains it.
    income_r: town production per hour (rates) and, for gold, what runs pay: total gold ever / battles played x
    runs per hour (= harvests per hour). need_r = share of the shopping list the stock in hand does not cover,
    at least surplus_floor. Per-unit value = need_r / income_r (hours of income per unit, weighted by need),
    divided by gold's so that gold = 1."""
    opts = opts_with(opts)
    need, items = shopping_list(save)
    have = save["resources"]
    st = save.get("stats") or {}
    battles = st.get("NumBattlesPlayed") or 0
    run_gold_h = (save["total_resources_ever"]["kGold"] / battles * opts["harvests_per_hour"]) if battles else 0.0
    rows, raw = [], {}
    for r in ("kGold", "kWheat", "kWood", "kStone"):
        inc = rates.get(r, 0.0) + (run_gold_h if r == "kGold" else 0.0)
        short = max(need.get(r, 0) - have.get(r, 0), 0)
        share = max(short / need[r], opts["surplus_floor"]) if need.get(r) else opts["surplus_floor"]
        raw[r] = share / inc if inc > 0 else None
        rows.append({"res": r, "need": need.get(r, 0), "have": have.get(r, 0), "short": short, "share": share,
                     "income_h": inc})
    g = raw["kGold"]
    V = dict(DEFAULT_VALUES)
    known = [v for v in raw.values() if v]
    for r in raw:
        v = raw[r] if raw[r] is not None else (max(known) if known else 1.0)  # no income at all: as scarce as the scarcest
        V[r] = v / g if g else 1.0
    V["kGem"] = 0.0
    plan = None
    if opts.get("value_basis") == "plan":
        # needs-based (plan_values), on the same scale: the town's income is worth what the shopping-list values make
        # it, so gains stay in familiar gold equivalents while their mix follows the plan's bottleneck
        inc = {row["res"]: row["income_h"] for row in rows}
        dem = plan_demand(save)
        stock = {r: float(have.get(r, 0)) for r in PLAN_RES}
        lam, w, T = plan_values(dem, stock, inc, opts.get("plan_p") or 4)
        _, hs = plan_hours(dem, stock, inc)
        if lam is not None:
            k = sum(inc[r] * V[r] for r in PLAN_RES) / sum(inc[r] * lam[r] for r in PLAN_RES)
            for r in PLAN_RES:
                V[r] = lam[r] * k
        plan = {"demand": dem, "stock": stock, "income_h": inc, "hours": hs, "plan_h": T, "weights": w,
                "p": int(opts.get("plan_p") or 4), "used": lam is not None}
    keys = GOALS[opts["goal"]]
    for key in keys:
        V[key] *= opts["goal_weight"]
    mlvl = market_level(save, opts)
    sell = market_sell(mlvl, opts, save.get("market_resources"))
    raised = market_floor(V, sell)   # after the goal weight: a unit sells for gold, worth V[gold] whatever the goal
    for row in rows:
        row["value"] = V[row["res"]]
        row["market_floor"] = sell[row["res"]] * V["kGold"] if row["res"] in sell else None
        row["raised"] = row["res"] in raised
    for k, v in (overrides or {}).items():
        V[k] = v
    return V, {"rows": rows, "items": items, "run_gold_h": run_gold_h, "goal": opts["goal"], "plan": plan,
               "goal_weight": opts["goal_weight"] if keys else 1.0, "market_lvl": mlvl, "market_sell": sell}


# ---------------------------------------------------------------- CLI


def _fmt(x, nd=1):
    return f"{x:.{nd}f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def report(args):
    import layout
    layout.load_save(args.save)
    layout.configure(lookahead_levels=args.lookahead, harvests_per_hour=args.harvests_per_hour,
                     values=dict(args.value), goal=args.goal, goal_weight=args.goal_weight, market=args.market)
    L, tiles, launch = layout.town_from_save(), layout.owned_tiles(), layout.launch_params()
    sc, r1, _ = layout.total_score(L, tiles, L, launch)
    eco = r1["economy"]
    V, why = layout.values()
    M = r1["model"]
    hph = M["opts"]["harvests_per_hour"]
    if args.json:
        print(json.dumps({"score": sc, "metrics": r1["metrics"], "values": V, "economy": {
            k: v for k, v in eco.items() if k not in ("per_src", "per_tile", "tile_gd")}}, indent=1, default=str))
        return
    nm = {k: f"{b.name}#{b.id}" for k, b in enumerate(L)}
    out = [f"Town economy from {os.path.relpath(args.save, ROOT)} (day {layout.SAVE.get('cur_day')}); "
           f"lookahead {M['opts']['lookahead_levels']} levels, {hph} harvests per hour", ""]
    out.append("Resources per hour, by source (steady state; a tile gives at most what it regrows)")
    for k, y in sorted(eco["per_src"].items(), key=lambda kv: -kv[1]):
        i, kind = M["src"][k]
        res, s, secs, w = M["b"][i]["harv"]
        out.append(f"  {nm[i]:<26} {y:7.1f} {RES_NAME[res]}/h   takes up to {s} per tile every {secs / 60:g} min"
                   + (f" (weight {w:g})" if w != 1 else ""))
    for r in RES:
        if eco["hourly"][r] or eco["burst"][r]:
            out.append(f"  {'total ' + RES_NAME[r]:<26} {eco['hourly'][r]:7.1f}/h idle + {eco['burst'][r]:.1f} per "
                       f"harvest = {eco['hourly'][r] + eco['burst'][r] * hph:.1f}/h")
    out += ["", "Resource tiles (regrowth ceiling, draw of the harvesters reaching it, yield, stock a harvest finds)"]
    for p in eco["per_tile"]:
        out.append(f"  {nm[p['i']]:<26} lvl {L[p['i']].lvl + 1} {RES_NAME[p['res']]:<6} regrows {p['regrow_h']:5.1f}/h"
                   + (f" (+{p['boost'] * 100:.0f}% booster)" if p["boost"] else "")
                   + f", draw {p['draw_h']:5.1f}/h, yield {p['yield_h']:5.1f}/h, cap {p['cap']}, "
                   + (f"harvest finds {p['stock']:.1f}" if p["reached"] else "workers do not reach it")
                   + ("" if p["takers"] else "  [no harvester]"))
    out += ["", f"XP aura: {eco['xp_h']:.1f} XP/h; Mansion gold {eco['gold_h']:.1f}/h; build points on exposed "
                f"scaffolds {eco['bp_h']:.1f}/h; stat points {eco['stat']:g}", "",
            "House abilities (tier 1 at shown level 4, tier 2 at 7, tier 3 at 9)"]
    seen = set()
    for b, m in zip(L, M["b"]):
        info = m.get("house")
        if not info or b.type in seen:
            continue
        seen.add(b.type)
        ab = B[b.type].get("upgrade_desc", "").replace("\n", " ")
        lv = "locked" if info["lvl"] is None else f"shown {info['lvl'] + 1}"
        state = (f"ACTIVE tier {info['tier']}" if info["tier"] else
                 f"inactive ({info['away']} level{'s' if info['away'] != 1 else ''} to go)" if info["unlocked"]
                 else "inactive (resident locked)")
        out.append(f"  {b.name:<20} {info['char']:<14} {lv:<9} {state:<28} {ab[:70]}")
    out += ["", "Values (gold equivalents per unit; resources derived from the save, see derive_values)"]
    for row in why["rows"]:
        out.append(f"  {RES_NAME[row['res']]:<6} shopping list {row['need']:6d}, in hand {row['have']:5d}, short "
                   f"{row['short']:5d} -> need {row['share']:.2f}; income {row['income_h']:7.1f}/h "
                   f"-> {V[row['res']]:.3g}" + (" (Market floor)" if row.get("raised") else ""))
    out.append(f"  Market: level {why['market_lvl']}, sells " + ", ".join(
        f"{RES_NAME[r]} {p:g}" for r, p in why["market_sell"].items()) + " gold per unit (floor on their values)"
        if why.get("market_lvl") else "  Market: none (no floor on resource values)")
    out.append(f"  (gold income counts runs: {why['run_gold_h']:.0f} gold/h = gold ever / battles x runs per hour)")
    out.append("  xp {xp:g}, build point {bp:g}, stat point {stat:g} per hour (judgement defaults)".format(**V))
    out.append(f"  shopping list: {'; '.join(why['items'])}")
    out += ["", "Layout value (gold-equivalent per hour, incl. structural terms) " + f"{sc:.1f}"]
    for k in ("v_production", "v_xp", "v_bp", "v_structure"):
        out.append(f"  {k:<14} {r1['metrics'][k]:.2f}")
    print("\n".join(out))


def check(args):
    """Model vs the measurements of 2 December (see notes/economy-model.md)."""
    import layout
    import odin
    old_p = os.path.join(ROOT, "data/raw/save/meta1_backup.yankai")
    new_p = os.path.join(ROOT, "data/raw/save/meta1.yankai")
    if not (os.path.exists(old_p) and os.path.exists(new_p)):
        raise SystemExit("needs data/raw/save/meta1_backup.yankai (03:07) and meta1.yankai (11:08) of 2 December")
    a, b = odin.load(old_p), odin.load(new_p)
    tot = lambda r: r["TotalResources"]["$array"]  # noqa: E731
    hours = (b["PlayTime"] - a["PlayTime"]) / 3600.0
    harvest = {"kWheat": 3 + 17 + 3, "kWood": 5 + 7 + 3, "kStone": 10 + 5 + 9}  # docs/before-after: 3 summaries
    layout.load_save(args.save)
    layout.configure(lookahead_levels=0, harvests_per_hour=args.harvests_per_hour, values={})
    L, tiles, launch = layout.town_from_save(), layout.owned_tiles(), layout.launch_params()
    _, r1, _ = layout.total_score(L, tiles, L, launch)
    eco = r1["economy"]
    print(f"Online play between the saves: {hours:.2f} h (PlayTime), harvests {b['NumHarvests'] - a['NumHarvests']}")
    for i, r in ((1, "kWheat"), (2, "kWood"), (3, "kStone")):
        gained = tot(b)[i] - tot(a)[i]
        idle = gained - harvest[r]
        print(f"  {RES_NAME[r]:<6} earned {gained:4d}, of which harvests {harvest[r]:3d}: idle {idle:4d} = "
              f"{idle / hours:6.1f}/h; model {eco['hourly'][r]:6.1f}/h idle, {eco['burst'][r]:.1f} per harvest")


VALUE_KEYS = ("kGold", "kWheat", "kWood", "kStone")


def values_for(save_path, market, goal="balanced", hph=None):
    """(values, why) for one save with the Market option `market` ('save', 'none' or a shown level)."""
    import layout
    layout.load_save(save_path)
    layout.configure(lookahead_levels=0, harvests_per_hour=hph or DEFAULT_OPTS["harvests_per_hour"], values={},
                     goal=goal, market=market)
    return layout.values()


def values_cmd(args):
    """Per-resource values on each save, without a Market and with one (levels 1-3: the same prices, see MARKET)."""
    hdr = f"{'save':<34} {'market':<7} " + " ".join(f"{RES_NAME[r]:>8}" for r in VALUE_KEYS) + "  raised by the floor"
    print(hdr)
    for path in args.saves:
        for m in ("save", "none", "1"):
            V, why = values_for(path, m, args.goal, args.harvests_per_hour)
            lbl = {"save": "save", "none": "none", "1": "lvl 1"}[m]
            if m == "save":
                lbl = f"save:{why['market_lvl'] or '-'}"
            up = [RES_NAME[r["res"]] for r in why["rows"] if r.get("raised")]
            print(f"{os.path.relpath(path, ROOT):<34} {lbl:<7} " + " ".join(f"{V[r]:8.3g}" for r in VALUE_KEYS)
                  + "  " + (", ".join(up) or "-"))


def selftest():
    """Market floor: synthetic values, the save's own Market (state, level), every goal, and the fixtures."""
    import glob
    ok = True

    def check(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        print(("OK   " if cond else "FAIL ") + msg)

    # floor on synthetic values: raises below-price resources only, never gold or crystal
    # the sell price as the game's code computes it (BuildingUtl.GetSellCost, MarketUI.SelectItem, BuildingMgr.PassDay)
    lv = {lvl: market_sell(lvl) for lvl in (1, 2, 3)}
    check(lv == {1: {"kWheat": 2, "kWood": 5, "kStone": 20}, 2: {"kWheat": 3, "kWood": 8, "kStone": 30},
                 3: {"kWheat": 4, "kWood": 10, "kStone": 40}},
          f"Market sell prices by level (0.1 + 0.05 x upgrade_lvl of SellCosts 20/50/200): {lv}")
    g1, m1 = market_order("kStone", 3, 0, 10000)
    g2a, m2 = market_order("kStone", 3, 0, 2500)
    g2b, m2 = market_order("kStone", 3, m2, 2500)
    days, m = 0, m1
    while m > 1:
        m, days = market_day(m), days + 1
    check(g1 == 400000 and market_price("kStone", 3, m1) == 1 and (g2a, g2b) == (100000, 17500) and days == 13,
          f"one Shift order of 10,000 stone at level 3 pays {g1} (then {market_price('kStone', 3, m1)} a unit); 5,000 as "
          f"two orders of 2,500 pays {g2a} + {g2b}; 10,000 sold halves back to 1 in {days} days")
    V = {"kGold": 1.0, "kWheat": 0.25, "kWood": 12.0, "kStone": 9.6, "kGem": 0.0}
    raised = market_floor(V, market_sell(3))
    check(V == {"kGold": 1.0, "kWheat": 4, "kWood": 12.0, "kStone": 40, "kGem": 0.0} and set(raised) == {"kWheat",
          "kStone"}, "market_floor (level 3) raises wheat to 4 and stone to 40, keeps wood 12 (above 10), gold and crystal")
    V = {"kGold": 4.0, "kWheat": 0.1, "kWood": 0.1, "kStone": 100.0}
    market_floor(V, market_sell(3))
    check(V == {"kGold": 4.0, "kWheat": 16, "kWood": 40, "kStone": 160}, "the floor scales with V[gold] (goal gold x4)")
    check(market_sell(None) == {} and market_floor({"kGold": 1.0, "kStone": 1.0}, {}) == {}, "no Market: no floor")
    check(market_sell(3, {"market_sell_share": 0.5}) == {"kWheat": 2, "kWood": 5, "kStone": 20},
          "market_sell_share scales the prices")
    check(market_sell(3, sold={"kStone": 2500}) == {"kWheat": 4, "kWood": 10, "kStone": 7},
          "the floor uses the save's MarketResources: stone after 2,500 sold sells for 7")
    # which Market the save owns
    mk = lambda st, lv: {"buildings": [{"type": "kMarket", "state": st, "upgrade_lvl": lv}]}  # noqa: E731
    check(market_level(mk("kNormal", 0)) == 1 and market_level(mk("kUpgrading", 1)) == 2
          and market_level(mk("kNormal", 2)) == 3, "save Market: shown level = upgrade_lvl + 1, also while upgrading")
    check(market_level(mk("kScaffold", 0)) is None and market_level({"buildings": []}) is None,
          "save Market: a scaffold or no Market gives no floor")
    check(market_level(mk("kNormal", 2), {"market": "none"}) is None and market_level({"buildings": []},
          {"market": 2}) == 2, "market option: 'none' ignores the save's, a level adds a what-if Market")
    try:
        market_level({}, {"market": 4})
        check(False, "market level 4 is refused")
    except ValueError:
        check(True, "market level 4 is refused")
    # fixtures: no fixture owns a Market, so 'save' = 'none'; with one, every value >= its price and gold = 1
    fx = sorted(glob.glob(os.path.join(ROOT, "data/fixtures/save-*.json")))
    check(len(fx) >= 1, f"{len(fx)} fixture saves")
    for path in fx:
        name = os.path.basename(path)
        for goal in ("balanced", "gold", "stone"):
            v0, w0 = values_for(path, "none", goal)
            vs, ws = values_for(path, "save", goal)
            v1, w1 = values_for(path, "1", goal)
            p1 = market_sell(1)
            good = (ws["market_lvl"] is None and vs == v0 and w1["market_lvl"] == 1
                    and all(v1[r] >= p1[r] * v1["kGold"] - 1e-9 for r in p1)
                    and all(v1[r] == max(v0[r], p1[r] * v0["kGold"]) for r in p1)
                    and all(v1[k] == v0[k] for k in v0 if k not in p1))
            check(good, f"{name} goal {goal}: no Market in the save; with one, wheat/wood/stone = max(derived, "
                        f"price x gold) ({', '.join(f'{RES_NAME[r]} {v0[r]:.3g}->{v1[r]:.3g}' for r in p1)})")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["report", "check", "values", "selftest"])
    ap.add_argument("saves", nargs="*", help="values: the saves to show (default: data/fixtures/save-*.json)")
    ap.add_argument("--save", default=os.path.join(ROOT, "data/save.json"))
    ap.add_argument("--lookahead", type=int, default=DEFAULT_OPTS["lookahead_levels"])
    ap.add_argument("--harvests-per-hour", type=float, default=DEFAULT_OPTS["harvests_per_hour"])
    ap.add_argument("--value", action="append", default=[], type=lambda s: (s.split("=")[0], float(s.split("=")[1])),
                    help="override a value, e.g. kStone=20 or xp=0.2")
    ap.add_argument("--goal", choices=sorted(GOALS), default="balanced", help="what the player is saving for (GOALS)")
    ap.add_argument("--goal-weight", type=float, default=DEFAULT_OPTS["goal_weight"])
    ap.add_argument("--market", default="save", help="Market for the value floor: save, none or a shown level 1-3")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    if a.cmd == "values":
        import glob
        a.saves = a.saves or sorted(glob.glob(os.path.join(ROOT, "data/fixtures/save-*.json")))
        return values_cmd(a)
    (report if a.cmd == "report" else check)(a)


if __name__ == "__main__":
    main()
