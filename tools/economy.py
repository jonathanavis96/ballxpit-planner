#!/usr/bin/env python3
"""BALL x PIT town economy: steady-state production in resources per hour, from the game data and the save.

    python3 tools/economy.py report [--json] [--save ...]   # engine-rs's report (`bxp report`)
    python3 tools/economy.py selftest                       # Market floor checks (synthetic + fixtures)

The production model, the harvest's share and the resource values are engine-rs's (economy.rs). What stays here: the options'
defaults, the buildings' facts (build_model), the resource-tile rule's rows and the Market prices. Python's own production
model was deleted on 4 Dec.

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
    "dead_penalty": 0.0,        # ... gold equivalents per hour off per tile out of range + x the bounce share missed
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


def _regrow_per_h(tts0, bonus, w):
    """Units per hour a tile regrows with its base timer tts0 (s), a booster of `bonus` at weight w."""
    if not tts0 or tts0 <= 0:
        return 0.0
    g0 = 3600.0 / tts0
    if w <= 0 or bonus <= 0:
        return g0
    g1 = 3600.0 / max(round(tts0 / (1.0 + bonus)), 1)
    return g0 + w * (g1 - g0)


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


# ---------------------------------------------------------------- values


# ---------------------------------------------------------------- CLI


def values_for(save_path, market, goal="balanced"):
    """engine-rs's resource values for one save with the Market option `market` ('save', 'none' or a shown level)."""
    import layout
    layout.load_save(save_path)
    layout.configure(lookahead_levels=0, harvests_per_hour=DEFAULT_OPTS["harvests_per_hour"], values={}, goal=goal, market=market)
    return layout.values()[0]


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
            v0, vs, v1 = (values_for(path, m, goal) for m in ("none", "save", "1"))
            p1 = market_sell(1)
            good = (vs == v0
                    and all(v1[r] >= p1[r] * v1["kGold"] - 1e-9 for r in p1)
                    and all(v1[r] == max(v0[r], p1[r] * v0["kGold"]) for r in p1)
                    and all(v1[k] == v0[k] for k in v0 if k not in p1))
            check(good, f"{name} goal {goal}: no Market in the save; with one, wheat/wood/stone = max(derived, "
                        f"price x gold) ({', '.join(f'{RES_NAME[r]} {v0[r]:.3g}->{v1[r]:.3g}' for r in p1)})")
    return ok


def main():
    if sys.argv[1:] == ["selftest"]:
        sys.exit(0 if selftest() else 1)
    if sys.argv[1:2] != ["report"]:
        raise SystemExit(__doc__.split("\n\n")[1])
    import harvest_sim
    os.execv(harvest_sim.BXP, [harvest_sim.BXP, *sys.argv[1:]])  # engine-rs's report


if __name__ == "__main__":
    main()
