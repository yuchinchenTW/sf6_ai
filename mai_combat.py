"""Contextual learning from offline SF6 battle samples. Distances are world units."""

import json
import math
import random
import sqlite3
import time
from collections import deque, namedtuple
from pathlib import Path

from mai_policy import MIX, sequence


CLOSE = 0.72
THROW_REACH = 0.78
WALL_NEAR = 6.4
MAI_ID = 28
RYU_ID = 1
CHUN_LI_ID = 4
INGRID_ID = 32
HONDA_ID = 20
SAGAT_ID = 25
C_VIPER_ID = 30
DHALSIM_ID = 8
JP_ID = 7
GUILE_ID = 18
DEE_JAY_ID = 11
LUKE_ID = 2
CAMMY_ID = 9
BLANKA_ID = 15
MARISA_ID = 17
JAMIE_ID = 21
JAMIE_FORWARD_THROW_REACH = 1.0  # Startup 715 connected from .997 after a walk-in.
JAMIE_STANDING_HP = 610
JAMIE_SWEEP = 638
JAMIE_SWEEP_RECOVERY = 15  # Frame data 9-15 active, zero-based motion frames 8-14.
JAMIE_GUARD_MOVES = (608,JAMIE_STANDING_HP,617,622,630,635,JAMIE_SWEEP,660,661)
# Motion frames are zero-based. The three hits start on frames 4, 6 and 11.
JAMIE_HP_RECOVERY = 14
# Distances between fighter origins at which Mai should guard an incoming strike.
# Walking forward closed a gap of 1.999 during crouching MP startup.
MARISA_GUARD_RANGE = {600:1.35, 604:1.50, 611:1.60, 613:1.44, 615:1.95, 621:1.17, 625:2.00, 633:1.34}
MARISA_HEAVY_FOLLOWUP = 611
MANON_ID = 5
# Command-table startup motion IDs by medal level, with the first active
# motion frame and a reaction distance allowing for movement during startup.
MANON_GRABS = {
    move:(first,reach)
    for moves,first,reach in (
        ((900,913,926,939,952),9,1.65),  # LP caught Mai from 1.619 on startup.
        ((901,914,927,940,953),7,1.48),
        ((902,915,928,941,954),4,1.25),
        ((907,920,933,946,959),7,1.63))
    for move in moves
}
BLANKA_THROW_REACH = 1.0  # Both normal throws caught Mai from separations of .800 to .993.
# First recovery frame and disadvantage on block. Rock Crusher hits on
# motion frames 19 and 21; Double Knee Bombs is active on 8-10 and 18-19.
BLANKA_MULTI_HIT_RECOVERY = {639:(22,3),640:(20,2)}
CAMMY_GUARD_NORMALS = (600,606,609,618,628,632)
# Normal Jus Cool follow-ups: end of active motion frames (exclusive), disadvantage on block.
DEE_JAY_FOLLOWUPS = {991:(14,3),994:(27,-1)}
AKUMA_ID = 22
# Ground Hadoken release motions: first active frame (zero-based), tracking limit.
# Two light shots reached Mai 61 and 62 game frames into the release.
AKUMA_HADOKEN = {906:(7,80),907:(5,56),908:(3,48)}
GUILE_PARRY_FLOOR = .5 + .4  # Parry startup plus the Drive lost blocking a medium Boom.
AKUMA_PARRY_FLOOR = .5 + .4  # Leave enough to block a medium after a missed parry.
RUSH_PARRY_DRAIN = .05  # Holding parry for the two forward taps cost up to .04 in the log.
GUILE_DRAKE_FANG_END = 22  # Second hit is active on zero-based motion frames 19-21.
# Time from motion start, including travel and both hits of the enhanced shot.
# The slow enhanced Boom hit at age 117 after Guile had already recovered.
GUILE_BOOM_WINDOW = {901:110,903:72,905:58,956:125,958:72,960:60}
JP_TORBALAN_GUARD = {972:"stand_guard",975:"stand_guard",973:"guard",976:"guard"}
JP_STRIBOG = {900:(21,2.01),901:(26,2.01),902:(42,2.15)}  # End of second hit (exclusive), guard distance.
HONDA_HEADBUTTS = (900,901,902)
ZANGIEF_ID = 6
# First recovery frame (zero-based) and observed threat distance, including approach.
ZANGIEF_GUARD_RANGE = {600:(9,1.94),617:(7,1.42),621:(10,1.49),627:(6,1.67),678:(11,1.60)}
ZANGIEF_RUNNING_GRAB = 923
JURI_ID = 16
JURI_THROW_REACH = 1.02  # Separation between player origins at observed throw startups.
SPD_START = (930,935,940,945)
OICHO_START = (983,993,998)  # Light, heavy and OD startups observed in offline matches.
# Response buffer around the furthest recorded catch (1.84 world units).
SPD_BUFFER = 2.05
DRIVE_RESERVE = 1.5
INPUT_DELAY = 3  # Observed from decision to the first frame of Mai's action.
Normal = namedtuple("Normal","command startup active on_block guard reach")
with Path(__file__).with_name("sf6_normals.json").open(encoding="utf8") as frame_file:
    NORMALS = {(int(fighter),int(move)):Normal(*data)
               for fighter,moves in json.load(frame_file)["fighters"].items() for move,data in moves.items()}


def can_spend(s,cost):
    return not s.get("burnout") and s["p1"]["drive"] >= cost+DRIVE_RESERVE


def drive_pressure(s):
    a,b=s["p1"],s["p2"]
    return (not s.get("burnout") and (s.get("opponent_burnout")
            or b["drive"]<=2 and a["drive"]-b["drive"]>=2))


def ryu_low_life_lead(s):
    a,b=s["p1"],s["p2"]
    return b["id"]==RYU_ID and 0<b["life"]<=1000 and a["life"]-b["life"]>=2000


def combo_funded(s,cost,finishes=False,*,opener_cost=0):
    drive=s["p1"]["drive"]
    reserve=1 if cost==3 else .5
    if s.get("mode") in (3,4) and s["p2"]["id"]==HONDA_ID:
        reserve=DRIVE_RESERVE
    if s["p2"]["id"]==C_VIPER_ID and cost==3:
        reserve=DRIVE_RESERVE
    if back_near_wall(s):
        reserve=2
    return not s.get("burnout") and (drive>=opener_cost+cost+reserve or finishes and drive>0)


ASSIST_START = {"light": 620, "medium": 616, "heavy": 605, "install": 616, "interrupt_jab": 620,
                "quick_punish":613,"standing_medium":610}
POKE_RANGE = 1.35
AKI_SUPERS = {1200: 1, 1223: 2, 1224: 2, 1225: 2, 1254: 3, 1260: 3}
# First conservative recovery frame and maximum ordinary block disadvantage.
# Multi-hit moves include the gaps and the final active frame.
AKI_RECOVERY = {
    600:(7,1), 601:(7,1), 603:(11,3), 606:(15,4), 609:(7,3), 612:(11,2), 615:(13,3),
    618:(6,1), 623:(10,3), 626:(13,8), 629:(8,2), 634:(10,0), 637:(16,3),
    667:(27,3), 668:(25,0), 850:(24,6), 902:(39,4), 921:(17,8), 925:(23,12),
    929:(17,20), 944:(26,14), 955:(46,3), 957:(50,3), 959:(55,3), 998:(26,3),
    1000:(26,0),
}
# First active frame, indexed by the engine action, for pre-contact checks.
AKI_STARTUP = {600:5,601:5,603:6,606:12,609:4,612:8,615:9,618:4,623:7,
               626:10,629:5,634:7,637:10,667:24,668:14,672:16,
               900:17,902:13,904:26,906:16,921:14,925:14,929:11,
               955:24,957:28,959:33}
GROUND_STARTERS = {"intercept","interrupt_jab","quick_punish","light","medium","heavy","rush_low","standing_medium"}
# (raw rush, cancel rush) from SF6 Training Tools' per-character command tables.
RUSH_MOVES = {fighter: pair for pair, fighters in (
    ((740,739),(1,2,7,8,11,12,13,14,19,21,22,26,32)),
    ((500,501),(3,5,9,10,16,27,29,31,33)),
    ((760,761),(4,28,30)), ((501,504),(6,17)), ((500,502),(15,)),
    ((731,730),(18,)), ((501,500),(20,)), ((740,741),(25,))
) for fighter in fighters}
THROW_ACTIONS = ("throw","back_throw","walk_throw")
RUSH_OPENERS = ("rush","rush_low","rush_throw","rush_overhead")
FAN_MOVES = {900,901,902,903,904,905,906,907,908,950,951,952,953,954,955,956,957,958}
FAN_ACTIONS = ("fan","held_fan","od_fan","double_fan")
OD_FAN_MOVES = {906,907,908,956,957,958}
BOOSTED_START = {950,952,954,956,1018,1019,1020,1021,1031,1032,1033,1034,
                 1057,1058,1059,1060,1070,1071,1072,1073,1225,1228}
NORMAL_START = {900,902,904,906,1012,1013,1014,1015,1024,1026,1027,1028,
                1047,1048,1049,1050,1063,1064,1065,1066,1219,1222}
SA3_CANCEL = {601,605,616,1012,1013,1014,1015,1018,1019,1020,1021,
              1024,1026,1027,1028,1031,1032,1033,1034}


def remaining(f):
    end = f.get("margin", -1)
    if end <= 0:
        end = f.get("length", 0)
    return max(0, end - f.get("move_frame", end))


def defending(s):
    a,b = s["p1"],s["p2"]
    return (a.get("hitstun",0) > 0 or a.get("blockstun",0) > 2 or
            b.get("combo",0) > 0 and a.get("damage_type",0) != 0)


def ingrid_air_special_threat(s):
    b=s["p2"]
    # Mai was hit nine frames after releasing back at a gap of 3.80.
    return b["id"]==INGRID_ID and b["move"]==1073 and gap(s)<=4.0 and not b.get("hitstun",0)


def dhalsim_air_teleport(s):
    b=s["p2"]
    return (b["id"]==DHALSIM_ID and b["move"]==1036 and 0<=b.get("move_frame",-1)<=21
            and b["y"]>.12 and not b.get("hitstun",0))


def recovery_guard(s):
    a,b = s["p1"],s["p2"]
    back = "left" if forward(s) == "right" else "right"
    if dhalsim_air_teleport(s):
        # The far teleport changed sides at frame 14. Lead the key change by
        # the input delay only while Dhalsim is still on the distant side.
        if 14-INPUT_DELAY<=b["move_frame"]<14 and gap(s)>=3.8:
            return (forward(s),)
        return (back,)
    return (back,) if b["y"] > 0.15 or (b["id"],b["move"])==(13,667) or mai_strike_guard(s)=="stand_guard" else (back,"down")


def dhalsim_long_strike(s):
    b=s["p2"]
    if b["id"]!=DHALSIM_ID or b["y"]>.12 or b.get("hitstun",0):
        return False
    frame=b.get("move_frame",-1)
    distance=gap(s)
    if b["move"]==616:
        # Contact on motion frame 18 after Mai started walking at gap 3.29.
        return 0<=frame<=18 and distance<=3.30
    normal=NORMALS.get((DHALSIM_ID,b["move"]))
    if not normal or normal.reach<=POKE_RANGE:
        return False
    # 5MK hit from 2.89 and Mai walked into it from 3.01 on frame 5.
    reach=3.02 if b["move"]==606 else normal.reach+.35
    return 0<=frame<normal.startup+normal.active-1 and distance<=reach


def jp_torbalan_guard(s):
    b=s["p2"]
    if b["id"]==JP_ID:
        return s.get("jp_torbalan_guard",JP_TORBALAN_GUARD.get(b["move"]))
    return None


def jp_projectile_guard(s):
    ghost=jp_torbalan_guard(s)
    if ghost:
        return ghost
    if (s["p2"]["id"]==JP_ID and s.get("jp_spike_in",999)<=8+s.get("read_lag_frames",0)
            and gap(s)>POKE_RANGE):
        return mai_strike_guard(s) or ("stand_guard" if s["p2"]["y"]>.12 else "guard")
    return None


def guile_jab_guard_distance(s):
    # Walking Mai moved another .05 per game frame while back was taking effect.
    return 1.48+.05*(INPUT_DELAY+min(s.get("read_lag_frames",0),2))


def guile_retreat_watch(s):
    a,b=s["p1"],s["p2"]
    if b["id"]!=GUILE_ID or b["move"]!=13 or b.get("move_frame",0)<8:
        return False
    back=8 if b["x"]>a["x"] else 4
    return (b.get("input_bits")==back and POKE_RANGE<gap(s)<=guile_jab_guard_distance(s)
            and 0<a["move"]<20 and max(a["y"],b["y"])<=.12 and not a["combo"]
            and not b.get("hitstun",0) and not b.get("blockstun",0)
            and not s.get("fan_in_flight") and not s.get("rush_path"))


def zangief_low_walk_distance(s):
    # Mai continued forward by .05 per tick after switching to down-back.
    return ZANGIEF_GUARD_RANGE[627][1]+.05*(INPUT_DELAY+min(s.get("read_lag_frames",0),2))


def mai_strike_guard(s):
    a,b=s["p1"],s["p2"]
    if (b["id"]==ZANGIEF_ID and b["move"] in ZANGIEF_GUARD_RANGE
            and max(a["y"],b["y"])<=.12 and not b.get("hitstun",0)
            and (b["move"] in (600,678) or back_near_wall(s))):
        end,reach=ZANGIEF_GUARD_RANGE[b["move"]]
        if b["move"]==627 and a["move"]==9:
            reach=zangief_low_walk_distance(s)
        if 0<=b.get("move_frame",-1)<end and gap(s)<=reach:
            return "guard"
    ghost=jp_torbalan_guard(s)
    if ghost:
        return ghost
    if b["id"]==JAMIE_ID and b["y"]<=.12 and not b.get("hitstun",0):
        frame=b.get("move_frame",-1)
        if b["move"]==JAMIE_SWEEP and 0<=frame<JAMIE_SWEEP_RECOVERY and gap(s)<=2.0:
            return "guard"
        if b["move"] in (660,661) and 0<=frame<24 and gap(s)<=1.95:
            return "stand_guard"  # 6MK is overhead; the MK follow-up also allows standing guard.
        if b["move"] in (622,630) and 0<=frame<=5 and gap(s)<=1.04:
            return "guard"  # Both caught Mai's buffered wake-up attacks at point blank.
        if b["move"]==617 and 0<=frame<11 and gap(s)<=NORMALS[JAMIE_ID,617].reach+.35:
            return "guard"  # Maintain back while the forward-moving 5MK is in range.
        if b["move"]==JAMIE_STANDING_HP and 0<=b.get("move_frame",-1)<JAMIE_HP_RECOVERY and gap(s)<=1.40:
            return "guard"
        if b["move"] in (608,635):
            normal=NORMALS[JAMIE_ID,b["move"]]
            if gap(s)<=normal.reach+.15 and 0<=b.get("move_frame",-1)<normal.startup+normal.active-1:
                return "guard"
    if b["id"]==MARISA_ID and b["y"]<=.12 and not b.get("hitstun",0):
        frame=b.get("move_frame",-1)
        if b["move"]==958 and 0<=frame<=17 and gap(s)<=2.26:
            return "stand_guard"  # Tonitrus hit the grounded target on motion frame 15.
        if b["move"]==905 and 0<=frame<=18 and gap(s)<=2.15:
            return "guard"  # A retreat released back during Gladius startup.
    if (b["id"]==MARISA_ID and b["move"] in MARISA_GUARD_RANGE and b["y"]<=.12
            and not b.get("hitstun",0) and gap(s)<=MARISA_GUARD_RANGE[b["move"]]):
        first_recovery,_=marisa_recovery(b["move"])
        if 0<=b.get("move_frame",-1)<first_recovery:
            return "guard"
    if b["id"]==MANON_ID and b["move"]==640 and not b.get("hitstun",0) and b["y"]<=.12:
        low=NORMALS[MANON_ID,640]
        if 0<=b.get("move_frame",-1)<low.startup+low.active-1 and gap(s)<=low.reach:
            return "guard"
    if b["id"]==BLANKA_ID and not b.get("hitstun",0):
        frame=b.get("move_frame",-1)
        if b["move"]==639 and 0<=frame<BLANKA_MULTI_HIT_RECOVERY[639][0] and gap(s)<=2.3:
            return "stand_guard"
        if b["move"]==640 and 0<=frame<BLANKA_MULTI_HIT_RECOVERY[640][0] and gap(s)<=2.1:
            return "guard"
        if b["move"] in (602,609,611,622,625,646) and b["y"]<=.12:
            normal=NORMALS[BLANKA_ID,b["move"]]
            # 2MK reached at 1.856 while Mai released back for a retreat.
            reach=1.88 if b["move"]==625 else normal.reach+.35
            if 0<=frame<normal.startup+normal.active-1 and gap(s)<=reach:
                return "guard"
        if (b["move"]==873 and 0<=frame<34 and gap(s)<=4.6
                and (back_near_wall(s) or a["drive"]<=2 or s.get("burnout"))):
            return "stand_guard"
    if b["id"]==DEE_JAY_ID and b["move"] in DEE_JAY_FOLLOWUPS:
        end,_=DEE_JAY_FOLLOWUPS[b["move"]]
        # The sway released Waning Moon from 2.67 and Funky Slicer from 2.48.
        if 0<=b.get("move_frame",-1)<end and gap(s)<=2.7 and not b.get("hitstun",0):
            return "stand_guard" if b["move"]==994 else "guard"
    # 6MP has two hits, on frames 20 and 21–23 (motion frames 19–22).
    # Rush carried it into range from 2.19 before the first hit.
    if (b["id"]==RYU_ID and b["move"]==660 and 0<=b.get("move_frame",-1)<=22
            and b["y"]<=.12 and not b.get("hitstun",0)
            and (gap(s)<=2.2 or s.get("rush_path") and gap(s)<=2.4)):
        return "stand_guard"
    if dhalsim_air_teleport(s):
        return "stand_guard"
    if dhalsim_long_strike(s):
        return "guard"
    if ingrid_air_special_threat(s):
        return "stand_guard"
    # Chun-Li can still hit with j.HK just above the floor on Mai's wake-up.
    if (b["id"]==CHUN_LI_ID and b["move"]==622 and 0<=b.get("move_frame",-1)<12
            and gap(s)<=2.4):
        return "stand_guard"
    # Ingrid's 4MK advances into contact on frame 8 from as far as 1.94.
    if (b["id"]==INGRID_ID and b["move"]==670 and 0<=b.get("move_frame",-1)<11
            and gap(s)<=2):
        return "guard"
    if b["y"]>.12:
        return None
    if b["id"]==CAMMY_ID and b["move"] in CAMMY_GUARD_NORMALS and not b.get("hitstun",0):
        normal=NORMALS[CAMMY_ID,b["move"]]
        # While Mai was stepping forward, 2LK hit from an initial gap of 1.617.
        reach=1.65 if b["move"]==628 else normal.reach+.35
        if b["move"]==606:
            reach=max(reach,1.76)  # The advancing 5HP closed from 1.752 to 1.222.
        if 0<=b.get("move_frame",-1)<normal.startup+normal.active-1 and gap(s)<=reach:
            return "guard"
    if (b["id"]==LUKE_ID and b["move"] in (623,629,634) and not b.get("hitstun",0)
            and (b["move"]!=629 or s.get("rush_path"))):
        normal=NORMALS[LUKE_ID,b["move"]]
        # A rush 2LK was still 1.67 away three ticks before it hit.
        if (0<=b.get("move_frame",-1)<normal.startup+normal.active-1
                and (s.get("rush_path") or gap(s)<=normal.reach+.35)):
            return "guard"
    if b["id"]==AKUMA_ID and b["move"] in (614,661) and not b.get("hitstun",0):
        normal=NORMALS[AKUMA_ID,b["move"]]
        # Skull Splitter hits on motion frames 19 and 21-23. Keep standing
        # through the one-frame gap, including when Drive Rush carries it forward.
        if 0<=b.get("move_frame",-1)<normal.startup+normal.active-1 and gap(s)<=normal.reach+.35:
            return "stand_guard" if b["move"]==661 else "guard"
    if b["id"]==GUILE_ID and not b.get("hitstun",0):
        frame=b.get("move_frame",-1)
        if b["move"]==639 and 0<=frame<GUILE_DRAKE_FANG_END and gap(s)<=1.9:
            # The overhead advanced from 1.53 to 1.29 before hitting.
            return "stand_guard"
        if b["move"] in (621,626,637) or b["move"]==656 and a["drive"]<=GUILE_PARRY_FLOOR:
            normal=NORMALS[GUILE_ID,b["move"]]
            # Mai's retreat and Guile's forward movement closed a 1.47 gap on 2LP.
            reach=1.48 if b["move"]==621 else normal.reach+.35
            if b["move"]==621 and a["move"]==9:
                reach=guile_jab_guard_distance(s)
            if 0<=frame<normal.startup+normal.active-1 and gap(s)<=reach:
                return "guard"
    if b["id"]==JP_ID and b["move"] in JP_STRIBOG and not b.get("hitstun",0):
        end,reach=JP_STRIBOG[b["move"]]
        if 0<=b.get("move_frame",-1)<end and gap(s)<=reach:
            return "guard"
    if b["id"]==JP_ID and b["move"]==613 and 0<=b.get("move_frame",-1)<5 and gap(s)<=1.42:
        return "guard"  # 2LP is active on frames 4-5.
    if b["id"]==JP_ID and b["move"]==618 and 0<=b.get("move_frame",-1)<7 and gap(s)<=1.19:
        return "guard"  # 2LK after JP's forward walk, active on frames 6-7.
    # A rush follow-up keeps moving into range during startup. If we guard,
    # select the stance from the current attack even before it reaches us.
    path = s.get("rush_path") or ""
    normal=NORMALS.get((b["id"],b["move"]))
    frame=b.get("move_frame",-1)
    rush_strike = path.endswith("/"+str(b["move"]))
    if (rush_strike and normal and 0<=frame<normal.startup+normal.active-1
            and normal.guard in ("low","overhead")):
        return "guard" if normal.guard=="low" else "stand_guard"
    if b["id"] not in (MAI_ID,JURI_ID,CHUN_LI_ID,INGRID_ID,SAGAT_ID,C_VIPER_ID,DHALSIM_ID,RYU_ID,JP_ID):
        return None
    # Swift Thrust (4/6MP) reaches farther than her crouching medium punch.
    if b["id"]==CHUN_LI_ID and b["move"]==625 and 0<=frame<9 and gap(s)<=1.397+.35:
        return "guard"
    if b["id"]==JURI_ID:
        if b["move"]==660 and gap(s)<=2.2:
            # Already at ground height during j.HK: block the landing attack
            # without committing to a fresh parry just before Juri can throw.
            return "stand_guard"
        # 5MK hits on frames 5–6 and 8–10; 4HK on 10–12 and 19–21.
        if ((b["move"]==612 and 0<=frame<10 and gap(s)<=1.78)
                or (b["move"]==677 and 0<=frame<21 and gap(s)<=2.07)):
            return "guard"
    if b["id"]==MAI_ID and gap(s)<=1.10:
        if b["move"]==620 and 0<=b.get("move_frame",-1)<7:
            return "guard"
        if b["move"]==635 and a.get("blocked_move") in (633,634) and a.get("blockstun",0)>0:
            return "guard"
    if (not normal or gap(s)>normal.reach+.35
            or not 0<=frame<normal.startup+normal.active-1):
        return None
    if (b["id"]==JURI_ID and b["move"] in (607,668)
            or b["id"]==JP_ID and b["move"]==616 and not b.get("hitstun",0)
            or b["id"]==C_VIPER_ID and b["move"]==606
            or b["id"]==CHUN_LI_ID and b["move"]==608
            or b["id"]==SAGAT_ID and b["move"]==633
            or b["id"]==SAGAT_ID and b["move"] in (611,627) and gap(s)<=normal.reach):
        return "guard"
    if normal.guard not in ("low","overhead"):
        return None
    return "guard" if normal.guard=="low" else "stand_guard"


def connected_normal_throw(mai_move,enemy_move,fighter):
    pair = (mai_move,enemy_move)
    return (pair in ((721,720),(725,724),(731,730))
            or fighter==ZANGIEF_ID and pair in ((729,728),(736,735))
            or fighter==GUILE_ID and pair in ((706,705),(710,709))
            or fighter==DHALSIM_ID and pair in ((722,721),(732,731))
            or fighter in (MAI_ID,CHUN_LI_ID,C_VIPER_ID) and pair==(726,725))


def throw_window(s):
    a,b = s["p1"],s["p2"]
    frame = b.get("move_frame", -1)
    if a["y"] > 0.12 or not 0 <= frame <= 8:
        return False
    # Chun-Li's caught throws started up to 0.962 units away in the match log.
    reach={JURI_ID:JURI_THROW_REACH,JAMIE_ID:.85,13:1.02,MAI_ID:1.02,CHUN_LI_ID:.97,CAMMY_ID:.97,BLANKA_ID:BLANKA_THROW_REACH,C_VIPER_ID:1.0,DHALSIM_ID:.92}.get(b["id"],.8)
    startup=b["move"] in (715,717) or b["id"]==DHALSIM_ID and b["move"]==719
    if b["id"]==ZANGIEF_ID and b["move"] in (712,717):
        startup,reach=True,.87  # Both throws connected at .86, including during Mai's rush.
    if b["id"]==JAMIE_ID and b["move"]==715:
        reach=JAMIE_FORWARD_THROW_REACH
    if b["id"]==GUILE_ID:
        # The five catches started at separations of 0.70 to 0.974.
        startup,reach=b["move"] in (700,701),.98
    if b["id"]==JP_ID and b["move"]==716:
        # JP began his back throw at 0.801 while Mai was still dashing.
        startup,reach=True,.82
    if startup and frame<=7 and gap(s)<=reach:
        if (b["id"]==ZANGIEF_ID and b["move"]==712 and b["y"]<=.12 and not a.get("hitstun",0)
                and not a.get("blockstun",0) and not b.get("hitstun",0)
                and a["move"]==340 and 0<remaining(a)<=4-frame
                and a.get("throw_invuln",0)<=4-frame):
            return True
        if (b["id"]==MAI_ID and a["move"]==341 and 0<remaining(a)<=3
                and 0<=a.get("throw_invuln",0)<=4-frame and not a.get("hitstun",0)):
            return True
        throw_invuln=a.get("throw_invuln",0)
        vulnerable=not throw_invuln or (b["id"] in (JAMIE_ID,JURI_ID,DHALSIM_ID,CAMMY_ID) and 0<throw_invuln<=4-frame)
        return (not a.get("hitstun",0) and vulnerable
                and a.get("blockstun",0)<=2
                and (a["move"] < 200 or 500<=a["move"]<520 or a["move"] in (760,762)))
    # These paired motions appear at the start of a connected normal throw.
    return connected_normal_throw(a["move"],b["move"],b["id"])


def locked(s):
    a = s["p1"]
    return (a["y"] > 0.12 or
            (200 <= a["move"] < 400 or a["move"] == 401 or a["move"] >= 600)
            and remaining(a) > 3)


def jp_embrace_frames_left(s):
    b=s["p2"]
    if (b["id"]!=JP_ID or b["move"] not in (1010,1016)
            or b.get("move_frame",-1)<0 or b.get("hitstun",0)):
        return None
    # Embrace starts on frame 26. At gap 2.01 it grabbed on motion
    # frame 33; allow for projectile travel before jumping at long range.
    travel=max(0,int((gap(s)-1)/.13))
    return 25+travel-b["move_frame"]-s.get("read_lag_frames",0)


def throw_response(s):
    if throw_window(s):
        return "break_throw"
    a,b = s["p1"],s["p2"]
    frame=b.get("move_frame",-1)
    observed_frame=frame+s.get("read_lag_frames",0)
    if (b["id"],b["move"])==(MARISA_ID,964):
        # Enfold changed from startup 964 to catch 965 four frames later.
        if (0<=frame and max(INPUT_DELAY,a.get("blockstun",0))+observed_frame<=4
                and gap(s)<=1.16 and max(a["y"],b["y"])<=.12
                and (0<a["move"]<200 and not 32<=a["move"]<=42 or 510<=a["move"]<=519)
                and not any(f.get("stop",0) or f.get("hitstun",0) for f in (a,b))):
            return "jump_grab"
        return None
    if b["id"]==MANON_ID and b["move"] in MANON_GRABS:
        first,reach=MANON_GRABS[b["move"]]
        free=(0<a["move"]<200 and not 32<=a["move"]<=42) or 500<=a["move"]<520
        if (free and frame>=0 and observed_frame+INPUT_DELAY<=first and gap(s)<=reach
                and max(a["y"],b["y"])<=.12 and not a["combo"] and not b.get("combo",0)
                and not any(f.get("stop",0) or f.get("hitstun",0) for f in (a,b))
                and a.get("blockstun",0)<=first-observed_frame
                and a.get("throw_invuln",0)<=first+2-observed_frame):
            return "jump_grab"
        return None
    until=jp_embrace_frames_left(s)
    if (until is not None and max(a["y"],b["y"])<=.12 and not a.get("stop",0)
            and not a.get("hitstun",0) and not 32<=a["move"]<=42):
        free=a["move"]<200 or 500<=a["move"]<520
        recovery=remaining(a) if a["move"]==482 else a.get("blockstun",0)
        if (free or a["move"]==482) and recovery+INPUT_DELAY<=until<=22:
            return "jump_grab"
    if (b["id"],b["move"])==(ZANGIEF_ID,ZANGIEF_RUNNING_GRAB):
        # From 1.814 away at motion frame 2, the run caught Mai on frame 24.
        if (0<=frame and observed_frame+max(INPUT_DELAY,a.get("blockstun",0))<=22
                and gap(s)<=SPD_BUFFER and max(a["y"],b["y"])<=.12
                and (0<a["move"]<200 and not 32<=a["move"]<=42 or 510<=a["move"]<520)
                and not any(f.get("hitstun",0) or f.get("stop",0) for f in (a,b))):
            return "jump_grab"
        return None
    spd=(b["id"]==ZANGIEF_ID and b["move"] in SPD_START and gap(s)<=SPD_BUFFER and observed_frame<=3
         and not 32<=a["move"]<=38)
    oicho=(b["id"]==HONDA_ID and b["move"] in OICHO_START and gap(s)<=1.45
           and observed_frame+INPUT_DELAY<=5)
    if (frame>=0 and (spd or oicho) and max(a["y"],b["y"])<=.12
            and not a.get("stop",0) and not b.get("hitstun",0)):
        if ((a["move"]<200 or 500<=a["move"]<520) and not a.get("hitstun",0)
                and a.get("blockstun",0)<=(5-frame if oicho else 2)):
            return "jump_grab"
        # After Honda's 660, Mai is still in grounded hit reaction 218 as
        # Oicho starts. Buffer up only if Mai recovers by the first grab frame.
        if (oicho and a["move"]==218 and a.get("margin",0)>0
                and max(a.get("hitstun",0),remaining(a))<=5-observed_frame):
            return "jump_grab"
    if ((b["id"],b["move"])==(13,1000) and 0<=b.get("move_frame",-1)<26
            and gap(s)<=1.82 and not locked(s) and a["y"]<=0.12
            and not a.get("hitstun",0) and a.get("blockstun",0)<=3
            and not (480<=a["move"]<490 and remaining(a)>3)):
        return "jump_grab"
    return None


def ground_threat(s,phase):
    b = s["p2"]
    if s.get("dhalsim_fire_guard") or s.get("guile_boom_guard") or s.get("akuma_fire_guard") or jp_projectile_guard(s):
        return True
    if dhalsim_long_strike(s):
        return True
    if b["id"]==HONDA_ID and b["move"] in OICHO_START and b.get("move_frame",-1)>=10:
        return False
    if b["id"]==ZANGIEF_ID and b["move"] in SPD_START and b.get("move_frame",-1)>=8:
        return False
    if (b["id"],b["move"])==(13,1000) and b.get("move_frame",0)>=26:
        return False
    if aki_super(s) in (1,3) and b.get("move_frame",0) >= 13:
        return False
    return (b["y"] <= 0.15 and 600 <= b["move"] < 1500 and not b.get("hitstun",0)
            and (gap(s) <= 2.2 or b["move"] >= 900) and not safe_punish(s,phase))


def jump_threat(s):
    b = s["p2"]
    if ingrid_air_special_threat(s):
        return True
    return ((b["y"] > 0.15 and gap(s)<=2.4 or 34<=b["move"]<=36 and gap(s)<=3.0)
            and not b.get("hitstun",0))


def jump_warning(s):
    b = s["p2"]
    if (b["id"]==DHALSIM_ID and b["move"]==38 and b["move_frame"]==0 and gap(s)<=1.45
            and b["y"]<=.15 and not b.get("hitstun",0)):
        return True
    return (gap(s)<=2.4 and b["y"]<=.15 and not b.get("hitstun",0)
            and (32<=b["move"]<=36 or 0<b["move"]<17 and (b.get("input_bits",0) or 0)&1))


def anti_air_window(s):
    a,b = s["p1"],s["p2"]
    distance = gap(s)
    if b["id"]==JAMIE_ID and b["y"]>.12:
        # The two frontal DPs hit after 9 and 10 frames. At .65 Jamie was
        # advancing .05 per frame and crossed over during the missed DP.
        advance=s.get("air_advance_per_frame")
        if advance is None:
            if b["move"]==37 and distance<=THROW_REACH:
                return False
        elif distance-max(0,advance)*(10+s.get("read_lag_frames",0))<.45:
            return False
    if b["id"]==LUKE_ID and b["y"]>.12:
        # Mai's five successful DPs hit 12-15 frames after the decision.
        # Retreat stops when Mai commits, so project Luke's own travel.
        advance=s.get("air_advance_per_frame")
        if advance is None:
            if distance<=THROW_REACH:
                return False
        elif advance*(15+s.get("read_lag_frames",0))>=distance:
            return False
    return (jump_threat(s) and not locked(s) and not defending(s) and not a.get("blockstun",0)
            and not a.get("stop",0) and not b.get("stop",0) and not b.get("full_invuln",0)
            and not (480<=a["move"]<490 and remaining(a)>3) and not can_walk_under(s)
            and .45<=distance<=1.45 and b["y"]>=.65 and not s.get("air_retreating")
            and (32<=b["move"]<=42 or 650<=b["move"]<=659 and 0<=b.get("move_frame",-1)<=5))


def marisa_recovery(move):
    if move==MARISA_HEAVY_FOLLOWUP:
        return 26,-2  # 5HP~HP is active on frames 24-26 and +2 on block.
    normal=NORMALS[MARISA_ID,move]
    return normal.startup+normal.active-1,-normal.on_block


def safe_punish(s,phase):
    b = s["p2"]
    if b["id"]==JAMIE_ID and b["move"] in (JAMIE_STANDING_HP,JAMIE_SWEEP):
        return bool(punish_action(s,phase=="after_block" or s.get("recent_block",False)))
    if b["id"]==MARISA_ID and b["move"] in MARISA_GUARD_RANGE:
        return bool(punish_action(s,phase=="after_block" or s.get("recent_block",False)))
    if b["id"]==MANON_ID and b["move"] in MANON_GRABS:
        return bool(punish_action(s,False))
    if b["id"]==BLANKA_ID and b["move"] in BLANKA_MULTI_HIT_RECOVERY:
        return bool(punish_action(s,s.get("recent_block",False)))
    if b["id"]==DEE_JAY_ID and b["move"] in DEE_JAY_FOLLOWUPS:
        return bool(punish_action(s,s.get("recent_block",False)))
    if b["id"]==GUILE_ID and b["move"] in (649,651):
        return False
    if b["id"]==13 and b["move"] in AKI_RECOVERY or (b["id"],b["move"])==(GUILE_ID,639):
        return bool(punish_action(s,s.get("recent_block",False)))
    # A late normal with a long remaining recovery is a whiff-punish candidate.
    return (remaining(b) >= 15 and b.get("move_frame",0) >= 12 and not b.get("stop",0)
            and (phase == "after_block" and b["move"] == s["p1"].get("blocked_move") and remaining(b) <= 25
                 or 600 <= b["move"] < 650 and b["move_frame"] >= 18))


def impact_start_motion(fighter):
    return 862 if fighter==JAMIE_ID else 855


def impact_response(s):
    a,b = s["p1"],s["p2"]
    if (b["move"] != impact_start_motion(b["id"]) or not 0 <= b.get("move_frame",-1) <= 23 or b["y"] > 0.12
            or gap(s) > 2.15 or a["y"] > 0.12 or a.get("hitstun",0)):
        return None
    # In burnout the displayed Drive is recovery progress. Buffer the
    # invincible SA2 in the last four frames of blockstun ahead of impact.
    stun=a.get("blockstun",0)
    delay=INPUT_DELAY+s.get("read_lag_frames",0)
    if (s.get("burnout") and cornered(s) and a["sa"]>=2 and gap(s)<=1.65
            and (0<a["move"]<200 or 500<=a["move"]<520) and not a.get("stop",0)
            and stun<=4 and b["move_frame"]+max(stun,delay)<25):
        return "impact_sa2"
    if (b["id"] in (MARISA_ID,JAMIE_ID) and s.get("burnout") and cornered(s)
            and (0<a["move"]<200 or 510<=a["move"]<=519) and not a.get("stop",0)
            and not b.get("stop",0) and 0<=stun<=4 and 14<=b["move_frame"]<=21 and gap(s)<=1.65):
        free=25-b["move_frame"]-max(stun,delay)
        # Both recorded DIs closed to .76 by frame 25. Only buffer SA1 if
        # its sixth frame can reach the incoming DI by its first active frame.
        if a["sa"]>=1 and free>=5 and (b["id"]==MARISA_ID or gap(s)<=.95):
            return "impact_sa1"
        if (free>=5 and gap(s)<=THROW_REACH and not b.get("full_invuln",0)
                and not b.get("throw_invuln",0)):
            return "back_throw"
        if b["id"]==MARISA_ID and free>=4:
            return "jump_over_di"
    if stun>2:
        return None
    # A normal that just made contact can cancel into DI even during hitstop.
    cancel = a["move"] in (601,605,613,614,615,616,623) and a.get("stop",0)>0
    if (locked(s) and not cancel) or (480 <= a["move"] < 490 and remaining(a)>3):
        return None
    if can_spend(s,1) or (b["id"]==JAMIE_ID and cornered(s) and not s.get("burnout") and a["drive"]>=1.5):
        return "counter_di"
    if a["sa"] >= 3 and gap(s) <= 0.9:
        return "sa3"
    if (a["sa"]>=1 and gap(s)<=.95 and not a.get("blockstun",0) and not locked(s)
            and b["move_frame"]+INPUT_DELAY+s.get("read_lag_frames",0)+6<=25):
        return "impact_sa1"
    if a["drive"] >= 1.5 and not s.get("burnout"):
        return "counter_di"
    if not locked(s):
        if a["drive"] >= 0.8 and not s.get("burnout") and b["move_frame"]>=14:
            return "impact_parry"
        if (b["id"]==JAMIE_ID and cornered(s) and a["sa"]>=1 and .95<gap(s)<=1.5
                and b["move_frame"]+delay+6<25):
            # At frame zero the DI was 1.26 away, then .83 on the next tick.
            # Hold guard until SA1 reaches instead of committing to a jump.
            return None
        if cornered(s) and b["move_frame"] <= 14 and not a.get("blockstun",0):
            return "jump_over_di"
    return None


def raw_impact_window(s):
    a,b = s["p1"],s["p2"]
    # A blocked DI in a true blockstring gives LOCK. Target a committed
    # recovery instead; frame advantage alone does not establish wall splat.
    return (abs(b["x"])>=WALL_NEAR and b["x"]*(b["x"]-a["x"])>0
            and b["drive"]==0 and can_spend(s,1) and 1.43<gap(s)<=1.85
            and a["move"]<200 and not defending(s) and not a["combo"]
            and not any(a.get(k,0) or b.get(k,0) for k in ("hitstun","blockstun","stop","full_invuln"))
            and max(a["y"],b["y"])<=.12 and remaining(b)>=26+INPUT_DELAY+s.get("read_lag_frames",0)
            and (b["move"] in (715,717) and b.get("move_frame",0)>=9
                 or b["id"]==ZANGIEF_ID and b["move"] in SPD_START and b.get("move_frame",0)>=8
                 or b["move"]==impact_start_motion(b["id"]) and b.get("move_frame",0)>=30))


def buffered_block(s):
    a,b = s["p1"],s["p2"]
    return (s.get("recent_block") and 0<a.get("blockstun",0)<=4 and not a.get("hitstun",0)
            and not b.get("combo",0) and a.get("blocked_move")==b["move"])


def punish_action(s,after_block):
    a,b = s["p1"],s["p2"]
    frame = b.get("move_frame",-1)
    stun_open = b["move"]==353 and b.get("move_frame",0)>=55 and b.get("full_invuln")==0
    if (s.get("di_wall_followup") and (b["move"] in (284,285,286,287) or stun_open)
            and a["combo"]<=1 and not locked(s) and not defending(s) and not a.get("stop",0)
            and not b.get("full_invuln",0) and not b.get("stop",0) and a["y"]<=.12 and b["y"]<=.12
            and (stun_open or b.get("hitstun",0)>=10)):
        return "heavy" if gap(s)<=1.35 else None
    if s.get("di_followup") and not locked(s) and not defending(s) and b["y"] <= 0.12:
        free = b.get("hitstun",0) - (remaining(a) if a["move"] in (855,856,857) else 0)
        if gap(s) <= CLOSE and free >= 10:
            return "heavy"
        if gap(s) <= 0.9 and free >= 7:
            return "medium"
        if CLOSE < gap(s) <= POKE_RANGE and free >= 8:
            return "intercept"
    if (locked(s) or a["combo"] or (defending(s) and not buffered_block(s)) or a.get("stop",0)
            or 480<=a["move"]<490 and remaining(a)>3
            or b["y"]>0.12 or b.get("stop",0) or b.get("hitstun",0) or gap(s)>1.43):
        return None
    recovery = remaining(b)
    if b["id"]==GUILE_ID and b["move"] in (649,651):
        # j.MK switched to landing on the next frame, then to 2LP three
        # frames later despite reporting 33 frames of remaining animation.
        return None
    # Oicho stays in its startup action on a miss, but changes action on a catch.
    # On landing, account for Mai's remaining landing frames before pressing 5HP.
    oicho_whiff = b["id"]==HONDA_ID and b["move"] in OICHO_START and frame>=10
    running_grab_whiff = ((b["id"],b["move"])==(ZANGIEF_ID,ZANGIEF_RUNNING_GRAB)
                          and frame>=47 and b.get("margin")==70 and a["y"]<=.12 and not 32<=a["move"]<=38)
    manon_whiff=False
    if b["id"]==MANON_ID and b["move"] in MANON_GRABS:
        if frame<MANON_GRABS[b["move"]][0]+3 or 32<=a["move"]<=38:
            return None
        manon_whiff=True
    if (oicho_whiff or manon_whiff or running_grab_whiff) and (b.get("full_invuln",0) or b.get("combo",0)):
        return None
    normal = 600 <= b["move"] < 650
    blocked = after_block and b["move"] == a.get("blocked_move")
    if blocked and b["id"]==HONDA_ID and b["move"] in HONDA_HEADBUTTS:
        return None  # The following landing animation leaves only three frames of advantage.
    data = AKI_RECOVERY.get(b["move"]) if b["id"]==13 else None
    if (b["id"],b["move"])==(JAMIE_ID,JAMIE_SWEEP):
        data=(JAMIE_SWEEP_RECOVERY,11)
        blocked |= a.get("blocked_move")==JAMIE_SWEEP and 120<=a["move"]<190
    if (b["id"],b["move"])==(JAMIE_ID,JAMIE_STANDING_HP):
        if a.get("blocked_move")==b["move"] and (blocked or a.get("blockstun",0) or 120<=a["move"]<190):
            return None  # Even the base version is only -3 after the last hit.
        data=(JAMIE_HP_RECOVERY,3)
    if b["id"]==MARISA_ID and b["move"] in MARISA_GUARD_RANGE:
        data=marisa_recovery(b["move"])
        blocked |= a.get("blocked_move")==b["move"] and (a.get("blockstun",0)>0 or 120<=a["move"]<190)
        if b["move"]==MARISA_HEAVY_FOLLOWUP:
            recovery=min(recovery,45-frame)
    if b["id"]==DEE_JAY_ID:
        data=DEE_JAY_FOLLOWUPS.get(b["move"])
    if (b["id"],b["move"])==(GUILE_ID,639):
        data=(GUILE_DRAKE_FANG_END,5)
    if b["id"]==BLANKA_ID and b["move"] in BLANKA_MULTI_HIT_RECOVERY:
        data=BLANKA_MULTI_HIT_RECOVERY[b["move"]]
        blocked |= a.get("blocked_move")==b["move"] and 120<=a["move"]<190
    od_dp_landing=b["id"]==RYU_ID and b["move"]==941 and s.get("ryu_od_dp_landing")
    if b["id"]==RYU_ID:
        if b["move"]==936:
            return None
        if od_dp_landing:
            if a["y"]>.12 or b.get("full_invuln",0):
                return None
            data=(0,40)
    known = NORMALS.get((b["id"],b["move"])) if s.get("known_normal") else None
    if known and not data:
        data = (known.startup+known.active-1,-known.on_block)
    delay = max(a.get("blockstun",0),remaining(a) if a["move"]>=600 else 0)
    if (oicho_whiff or manon_whiff or running_grab_whiff) and a["move"]==39:
        delay=max(delay,remaining(a))
    if data:
        first,disadvantage = data
        if frame < first:
            return None
        if blocked:
            # Rush-enhanced normals and burnout give the attacker more advantage.
            if s.get("rush_path") and normal and s["rush_path"].count("/")==1:
                disadvantage -= 4
            if s.get("burnout"):
                disadvantage -= 4
            recovery = min(recovery,disadvantage+delay)
    whiff = normal and frame >= max(16,s.get("first_contact_frame",10)+6)
    throw_whiff = (b["move"] in (715,717) and frame >= 9
                   or oicho_whiff or manon_whiff or running_grab_whiff
                   or b["id"]==ZANGIEF_ID and b["move"] in SPD_START and frame>=8)
    impact_whiff = b["move"] == impact_start_motion(b["id"]) and frame >= 30
    aki_sa = aki_super(s)
    # SA2's projectile lingers between hits. Only use the late end of recovery.
    if aki_sa and not (frame >= 13 if aki_sa != 2 else blocked and frame >= 104 and recovery <= 19):
        return None
    if not (data or aki_sa or whiff or throw_whiff or impact_whiff or
            blocked and frame >= 8 and recovery <= 22 and (normal or b["move"] >= 900)):
        return None
    # Inputs during the end of blockstun can be buffered. On a whiff the
    # observed input delay consumes part of the remaining recovery instead.
    window = recovery - max(delay, INPUT_DELAY-1+s.get("read_lag_frames",0))
    distance = gap(s)
    if (oicho_whiff or manon_whiff or od_dp_landing or running_grab_whiff) and window>=NORMALS[MAI_ID,605].startup+1 and distance<=1.43:
        return "heavy"
    if window>=13 and (distance<=CLOSE or b["id"]==ZANGIEF_ID and b["move"] in SPD_START and distance<=1.43):
        return "heavy"
    if distance <= 1.04 and window >= 7:
        return "medium"
    if distance <= 0.94 and window >= 6:
        return "interrupt_jab"
    if (data or blocked and normal) and distance<=0.98 and window>=4:
        return "quick_punish"
    if POKE_RANGE < distance <= 1.43 and window >= 11:
        return "heavy"
    return "intercept" if CLOSE < distance <= POKE_RANGE and window >= 8 else None


def aki_super(s):
    b = s["p2"]
    if b["id"] == 13:
        return AKI_SUPERS.get(b["move"])
    return None


def medium_punish(s):
    b = s["p2"]
    if b["id"]==JAMIE_ID and b["move"] in (JAMIE_STANDING_HP,JAMIE_SWEEP):
        return punish_action(s,s.get("recent_block",False))=="medium"
    if b["id"]==MARISA_ID and b["move"] in MARISA_GUARD_RANGE:
        return punish_action(s,s.get("recent_block",False))=="medium"
    if b["id"]==BLANKA_ID and b["move"] in BLANKA_MULTI_HIT_RECOVERY:
        return punish_action(s,s.get("recent_block",False))=="medium"
    if b["id"]==DEE_JAY_ID and b["move"] in DEE_JAY_FOLLOWUPS:
        return punish_action(s,s.get("recent_block",False))=="medium"
    if b["id"]==GUILE_ID and b["move"] in (649,651):
        return False
    if b["id"]==13 and b["move"] in AKI_RECOVERY or (b["id"],b["move"])==(GUILE_ID,639):
        return punish_action(s,s.get("recent_block",False))=="medium"
    return (CLOSE < gap(s) <= 0.9 and b["y"] <= 0.15 and b["move"] >= 600
            and b["move"] == s["p1"].get("blocked_move") and not b.get("stop",0)
            and b.get("move_frame",0) >= 12 and 10 <= remaining(b) <= 22)


def back_near_wall(s,threshold=WALL_NEAR-1):
    x, enemy = s["p1"]["x"], s["p2"]["x"]
    return (x <= -threshold and x < enemy) or (x >= threshold and x > enemy)


def cornered(s):
    return back_near_wall(s,WALL_NEAR)


def manon_free_to_act(s):
    b=s["p2"]
    return (b["id"]==MANON_ID and not s.get("fan_in_flight")
            and not b.get("blockstun",0) and not b.get("hitstun",0)
            and (0<b["move"]<20 or 120<=b["move"]<190 and remaining(b)==0))


def manon_free_with_life_lead(s):
    return manon_free_to_act(s) and 0<s["p2"]["life"]<=1500 and s["p1"]["life"]>s["p2"]["life"]


def throw_open(s,from_rush=False):
    a,b = s["p1"],s["p2"]
    if b["id"]==JAMIE_ID and s.get("mai_just_rose") and b["move"]==13:
        return False
    parry = b["id"]==13 and b["move"] in (480,489)
    dash = from_rush and a["move"]==760 and a.get("move_frame",0)>=8
    return (gap(s) <= THROW_REACH and not manon_free_with_life_lead(s)
            and not defending(s) and (dash or not locked(s)) and not a["combo"]
            and not s.get("rush_path") and not s.get("pending_input")
            and not a.get("stop",0) and not a.get("blockstun",0) and not 200<=a["move"]<400
            and a["y"] <= 0.12 and b["y"] <= 0.12
            and b.get("throw_invuln",0) == 0 and b.get("hitstun",0) == 0
            and not b.get("stop",0) and b.get("blockstun",0) == 0
            and (parry or 0 < b["move"] < 17 or 120 <= b["move"] < 190))


def delayed_tech_allowed(s):
    b=s["p2"]
    return not 330<=b["move"]<=344 and not manon_free_with_life_lead(s) and (b["id"]!=GUILE_ID or throw_open(s))


def marisa_walk_throw_late(s):
    b=s["p2"]
    if (b["id"]!=MARISA_ID or not 120<=b["move"]<190 or gap(s)<=THROW_REACH
            or s.get("fan_in_flight") or b.get("hitstun",0)):
        return False
    # Mai covered .05 per walking frame. At 1.14, three frames of blockstun
    # were left, and Marisa's 2LP reached Mai before she could throw.
    walk_frames=math.ceil((gap(s)-THROW_REACH)/.05)
    return walk_frames>b.get("blockstun",0)


def approach_throw(s):
    a,b = s["p1"],s["p2"]
    parry = b["id"]==13 and b["move"] in (480,489) and remaining(b)>=10
    waking = 340<=b["move"]<=342 and 1<=remaining(b)<=18
    reach = 1.38 if waking or parry or 120<=b["move"]<190 else 1.16 if cornered(s) else 1.05
    return (gap(s) <= reach and not manon_free_with_life_lead(s) and not marisa_walk_throw_late(s)
            and not defending(s) and not locked(s) and b["y"] <= 0.12
            and not s.get("rush_path") and not s.get("pending_input") and not a["combo"] and not a.get("stop",0)
            and not a.get("blockstun",0) and not b.get("stop",0)
            and (waking or b.get("hitstun",0) == 0 and (parry or 0 < b["move"] < 17 or 120 <= b["move"] < 190))
            and (a["move"] < 200 or 500 <= a["move"] < 520))


def pressure_throw(s,phase):
    a,b = s["p1"],s["p2"]
    if throw_open(s):
        if cornered(s):
            return "back_throw"
        if 120<=b["move"]<190 or phase=="after_our_blocked_hit":
            return "throw"
    if not approach_throw(s):
        return None
    waiting = 120<=b["move"]<190 or 340<=b["move"]<=342 or phase=="after_our_blocked_hit"
    if waiting or (cornered(s) and not s.get("approaching") and b.get("move_frame",0)>=4
                   and (a["move"]<200 or gap(s)<=1.05)):
        return "walk_throw"
    return None


def guard_saihasho(s):
    if not s.get("saihasho_active") or s["p1"]["y"]>.12:
        return False
    move=s["p2"]["move"]
    return (s.get("saihasho_od") and move==922
            or 0<move<20 and (s.get("saihasho_od") or gap(s)>POKE_RANGE))


def marisa_retreat_space(s):
    b=s["p2"]
    return (b["id"]==MARISA_ID and b["move"]==13 and (s.get("burnout") or s["p1"]["drive"]<=1)
            and 1.50<gap(s)<=3 and not s.get("approaching") and b.get("move_frame",-1)>=0
            and b.get("input_bits")== (8 if b["x"]>s["p1"]["x"] else 4))


def reclaim_space(s):
    a,b = s["p1"],s["p2"]
    if (not back_near_wall(s) or locked(s) or defending(s) or a.get("stop",0) or b.get("stop",0)
            or a.get("blockstun",0) or s.get("rush_path") or 200<=a["move"]<400 or gap(s)<=1.05):
        return False
    if 330<=b["move"]<=342 and remaining(b)>=10:
        return True
    mobile=0<a["move"]<200 or s.get("burnout") and a["move"] in (511,512,516)
    if (not mobile or a["combo"] or max(a["y"],b["y"])>.12 or jump_warning(s)
            or s.get("pending_input") or s.get("fan_in_flight") or s.get("read_lag_frames",0)>2):
        return False
    distance = gap(s)
    if 0<b["move"]<17:
        if guard_saihasho(s):
            return False
        if marisa_retreat_space(s):
            return True
        # Before we reach the wall, stop outside Gief's observed grab range.
        stop_at = SPD_BUFFER if b["id"]==ZANGIEF_ID and not cornered(s) else 1.43
        if (b["id"]==ZANGIEF_ID and 0<a["move"]<20 and b["move"]==5
                and b.get("input_bits")== (10 if b["x"]>a["x"] else 6)):
            # Stop before the queued forward walk carries Mai into an immediate 2LK.
            stop_at=max(stop_at,zangief_low_walk_distance(s))
        return (stop_at<distance<=2.65 and b.get("move_frame",0)>=3
                and not ((b.get("input_bits") or 0)&~14))
    normal = NORMALS.get((b["id"],b["move"]))
    return (normal is not None and normal.startup+normal.active<=b.get("move_frame",-1)
            and remaining(b)>=5+s.get("read_lag_frames",0) and distance>normal.reach+.25
            and not s.get("recent_block"))


def hold_ground(s):
    if not back_near_wall(s) or jump_threat(s) or jump_warning(s) or s.get("rush_path"):
        return False
    b = s["p2"]
    normal = NORMALS.get((b["id"],b["move"]))
    return ((0<b["move"]<17 and not ((b.get("input_bits") or 0)&~14))
            or normal is not None and normal.guard!="overhead" and b["y"]<=.12)


def check_approach(s):
    a,b = s["p1"],s["p2"]
    mobile=0<a["move"]<200 or s.get("burnout") and a["move"] in (511,512,516)
    if (not (cornered(s) or b["id"]==ZANGIEF_ID) or not 0<b["move"]<17 or not mobile
            or a["combo"] or max(a["y"],b["y"])>.12 or defending(s)
            or any(a.get(k,0) or b.get(k,0) for k in ("stop","hitstun","blockstun","full_invuln"))
            or s.get("rush_path") or s.get("pending_input") or s.get("poke_risk")
            or (b.get("input_bits") or 0)&~14 or s.get("read_lag_frames",0)>2):
        return None
    if not s.get("approaching") and not (cornered(s) and b.get("move_frame",0)>=4):
        return None
    if b["id"]==ZANGIEF_ID and b["move"]!=9:
        # A held crouch and a backward walk both lasted long enough to pass
        # the corner timeout. Neither is an advancing target.
        return None
    if (b["id"] in (ZANGIEF_ID,MAI_ID) and b.get("move_frame",0)<3
            or risky_neutral_poke(s)):
        return None
    distance = gap(s)
    if b["id"]!=ZANGIEF_ID and not s.get("approaching") and distance<=1.1:
        return None
    if distance<=.94:
        return "quick_punish"
    if distance<=POKE_RANGE:
        return "intercept"
    if distance<=1.43:
        return "heavy"
    return None


def opener_watch_frames(s,action,phase):
    a,b = s["p1"],s["p2"]
    if s.get("rush_path") or s.get("fan_in_flight") or s.get("pending_input"):
        return 0
    if (b["id"]==ZANGIEF_ID and action=="heavy" and phase=="approach_check"
            and back_near_wall(s) and POKE_RANGE<gap(s)<=1.43
            and not b.get("hitstun",0) and not b.get("blockstun",0)):
        if a["move"]==5 and 0<=a.get("move_frame",-1)<INPUT_DELAY and b["move"]==9 and s.get("approaching"):
            return INPUT_DELAY
        if a["move"]==9 and b["move"]==5 and b.get("input_bits")== (10 if b["x"]>a["x"] else 6):
            return INPUT_DELAY+1  # 2LK and 2MP began three and four ticks after the heavy was chosen.
    if b["id"]==JAMIE_ID and not b.get("hitstun",0) and not b.get("blockstun",0):
        down_back=b.get("input_bits")== (10 if b["x"]>a["x"] else 6)
        walking_in=b["move"]==9 and (s.get("approaching") or b.get("input_bits")== (4 if b["x"]>a["x"] else 8))
        if (phase=="approach_check" and action=="heavy" and cornered(s) and walking_in
                and a["move"]==5 and 0<=a.get("move_frame",-1)<INPUT_DELAY and POKE_RANGE<gap(s)<=1.43):
            return INPUT_DELAY
        if phase=="react" and b["move"]==5 and down_back and 1.20<gap(s)<=1.48:
            held_crouch=b.get("move_frame",-1)>=30
            if action=="intercept" and a["move"]==5:
                if abs(b["x"])>=WALL_NEAR or held_crouch and gap(s)<=POKE_RANGE:
                    return INPUT_DELAY
            if action=="standing_medium" and a["move"]==5 and held_crouch and gap(s)>POKE_RANGE:
                return 5  # From stationary crouch at 1.443, Jamie started 2MK on tick five.
            if action=="standing_medium" and a["move"]==9 and 0<=a.get("move_frame",-1)<=INPUT_DELAY:
                return INPUT_DELAY+1
        if action=="intercept":
            if (phase=="after_block" and a["move"]==13 and 0<=a.get("move_frame",-1)<INPUT_DELAY
                    and walking_in and gap(s)<=JAMIE_FORWARD_THROW_REACH):
                return INPUT_DELAY
            if (phase=="react" and a["move"]==9 and b["move"]==5 and down_back
                    and b.get("move_frame",-1)>=30 and 1.20<gap(s)<=POKE_RANGE):
                return INPUT_DELAY
            if phase=="after_block" and 120<=a["move"]<190 and walking_in and gap(s)<=1.48:
                return INPUT_DELAY
            if phase=="react" and a["move"]==6 and walking_in and gap(s)<=POKE_RANGE:
                return INPUT_DELAY
            if (phase=="after_block" and cornered(s) and gap(s)<=.85 and a["move"]==b["move"]==5
                    and a.get("move_frame")==0 and down_back):
                return INPUT_DELAY
    if (b["id"]==MARISA_ID and phase in ("react","approach_check") and not b.get("hitstun",0)
            and not b.get("blockstun",0)):
        if (action=="standing_medium" and s.get("burnout") and back_near_wall(s)
                and a["move"]==516 and b["move"]==5 and POKE_RANGE<gap(s)<=1.48):
            # The incoming 5MP started five frames after the medium was queued.
            return 2*INPUT_DELAY
        enemy_back = 8 if b["x"]>a["x"] else 4
        down_back = b.get("input_bits")== (enemy_back|2)
        if (down_back and b["move"]==5 and back_near_wall(s) and POKE_RANGE<gap(s)<=1.48):
            if action=="standing_medium" and a["move"]==9 and 0<=a.get("move_frame",-1)<=INPUT_DELAY:
                return INPUT_DELAY  # DI began one frame after the uncancellable kick was queued.
            if action=="heavy" and a["move"]==516 and s.get("burnout"):
                # The second trade cost Mai her last 803 HP and dealt only 960.
                return 2*INPUT_DELAY if a["life"]<=960<b["life"] else INPUT_DELAY
        if action=="intercept" and 1.04<gap(s)<=POKE_RANGE:
            if (a["move"]==b["move"]==5 and 0<=b.get("move_frame",-1)<10
                    and down_back):
                return INPUT_DELAY
            if (1.20<gap(s) and back_near_wall(s) and a["move"]==5
                    and 0<=a.get("move_frame",-1)<INPUT_DELAY):
                holding_guard = b["move"]==5 and down_back and b.get("move_frame",-1)>=10
                starting_retreat = (b["move"]==13 and b.get("input_bits")==enemy_back
                                    and 0<=b.get("move_frame",-1)<=INPUT_DELAY)
                if holding_guard or starting_retreat:
                    return INPUT_DELAY
            if a["move"]==b["move"]==9 and b.get("input_bits")== (4 if b["x"]>a["x"] else 8):
                return INPUT_DELAY
        if action in ("heavy","intercept") and 1.20<gap(s)<=1.43:
            near_wall = back_near_wall(s)
            if a["move"]==9 and down_back and (b["move"]==5 or action=="heavy" and near_wall and b["move"]==4):
                return INPUT_DELAY
            if near_wall and b["move"]==9 and (s.get("approaching") or b.get("input_bits")== (4 if b["x"]>a["x"] else 8)):
                fresh_walk = a["move"]==9 and 0<=a.get("move_frame",-1)<=INPUT_DELAY
                if a["move"]==13 or action=="heavy" and (fresh_walk or s.get("burnout") and a["move"]==516):
                    return INPUT_DELAY
    if (action in ("light","medium") and phase=="react" and manon_free_with_life_lead(s)
            and gap(s)<=THROW_REACH and b["move"]==5 and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)):
        return INPUT_DELAY
    if b["id"]==MANON_ID and action=="intercept" and phase in ("react","approach_check","after_block"):
        if (a["move"]==b["move"]==9 and a.get("move_frame",-1)>=INPUT_DELAY
                and b.get("move_frame",-1)>=10 and 1.20<gap(s)<=POKE_RANGE):
            # Both had walked into range; Manon switched to 2LP on the next frame.
            return INPUT_DELAY
        if (a["move"]==5 and b["move"]==9 and 0<=b.get("move_frame",-1)<=5
                and (s.get("approaching") or b.get("input_bits")== (4 if b["x"]>a["x"] else 8))
                and CLOSE<gap(s)<=1.25):
            return INPUT_DELAY
        if (a["move"]==9 and b["move"]==5 and 1.20<gap(s)<=POKE_RANGE
                and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)):
            return INPUT_DELAY
    if (b["id"]==BLANKA_ID and action in ("intercept","medium")
            and phase in ("react","after_block","approach_check")):
        if b["move"]==5 and 0<=b.get("move_frame",-1)<INPUT_DELAY and gap(s)<=POKE_RANGE:
            # Older snapshots only have Mai's last blocked move. Live telemetry
            # also sees the transition after parry, when that ID can be stale.
            if s.get("blanka_crouch_after_knees", (phase=="after_block" or cornered(s))
                     and a.get("blocked_move")==640 and 120<=a["move"]<190):
                return INPUT_DELAY-b["move_frame"]
        if (action=="intercept" and b["move"]==9 and cornered(s) and s.get("burnout")
                and s.get("approaching") and 0<=b.get("move_frame",-1)<INPUT_DELAY and gap(s)<=POKE_RANGE):
            return INPUT_DELAY  # A walk-in at 1.133 changed to 5MK two frames later.
        if (phase=="after_block" and a.get("blocked_move")==640 and 120<=a["move"]<190
                and b["move"]==9 and 0<=b.get("move_frame",-1)<INPUT_DELAY
                and s.get("approaching") and gap(s)<=1.20):
            return INPUT_DELAY  # At 1.173 the walk became 2LP two ticks later.
        # Both throw startups appeared one tick after a strike was buffered against down-back.
        if (b["move"]==5 and 0<a["move"]<20 and gap(s)<=BLANKA_THROW_REACH and b.get("move_frame",0)>=INPUT_DELAY
                and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)):
            return INPUT_DELAY
    if b["id"]==CAMMY_ID and phase in ("react","after_block","approach_check"):
        if (b["move"]==5 and b.get("move_frame",0)>=INPUT_DELAY
                and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)):
            if action in ("light","medium","throw","back_throw") and a["move"]==5 and gap(s)<=CLOSE:
                return INPUT_DELAY  # A point-blank crouch turned into 4MP on the next frame.
            if (action in ("intercept","heavy") and a["move"]==9 and 0<=a.get("move_frame",-1)<INPUT_DELAY
                    and CLOSE<gap(s)<=1.43):
                return INPUT_DELAY  # Cammy started 2LP while Mai took her first steps forward.
        if (action=="intercept" and 120<=a["move"]<190 and b["move"]==9 and s.get("approaching")
                and CLOSE<gap(s)<=POKE_RANGE):
            return INPUT_DELAY
    if b["id"]==CAMMY_ID and action=="intercept" and phase in ("react","after_block","approach_check"):
        if a["move"]==b["move"]==5 and b.get("move_frame")==0 and CLOSE<gap(s)<=.94:
            return INPUT_DELAY  # At .877 Cammy switched from crouch to 2LK on the next frame.
        if (a["move"]==13 and 0<=a.get("move_frame",-1)<INPUT_DELAY and b["move"]==9
                and s.get("approaching") and CLOSE<gap(s)<=1.04):
            return INPUT_DELAY  # At 1.02 Cammy started 4MP two frames into Mai's retreat.
    if b["id"]==CAMMY_ID and POKE_RANGE<gap(s)<=1.48:
        # 5LK started on tick one against stationary 5MK. Mai's walking 5MK hit.
        if (action=="standing_medium" and phase in ("react","after_block")
                and a["move"]==b["move"]==5):
            return INPUT_DELAY
        if (action=="heavy" and phase=="approach_check" and cornered(s)
                and b["move"]==9 and s.get("approaching")):
            return INPUT_DELAY  # Cammy switched from walking to 2LK on tick three.
    if b["id"]==LUKE_ID and phase in ("react","after_block","approach_check"):
        crouch_block=b["move"]==5 and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)
        if action=="intercept" and CLOSE<gap(s)<=POKE_RANGE:
            if a["move"]==b["move"]==9 and s.get("approaching"):
                return INPUT_DELAY  # Luke switched from walking to 2MP on tick three.
            if crouch_block and (gap(s)>1.04 or b.get("move_frame")==0):
                return INPUT_DELAY  # 2MK at midrange, or a throw from a fresh crouch.
        if action=="standing_medium" and s.get("burnout") and crouch_block and POKE_RANGE<gap(s)<=1.48:
            return 6  # Luke started 2MP on tick six.
    if b["id"]==DEE_JAY_ID and phase in ("react","after_block","approach_check"):
        if (action=="standing_medium" and a["move"]==9 and b["move"]==5
                and b.get("move_frame",0)>=NORMALS[MAI_ID,610].startup
                and POKE_RANGE<gap(s)<=1.48):
            # From an established crouch Dee Jay switched to 2LP on ticks 1 and 7.
            return 7
        if (action=="intercept" and CLOSE<gap(s)<=POKE_RANGE and s.get("approaching")
                and (b["move"]==9 or b["move"]==5 and b.get("move_frame")==0)):
            return INPUT_DELAY  # Walk into 5LK, or a new crouch into 2LK.
    if (b["id"]==AKUMA_ID and action=="intercept" and phase in ("react","after_block","approach_check")
            and CLOSE<gap(s)<=POKE_RANGE):
        # Walk-ins switched to a strike in 1-2 frames or a throw in 2-4.
        # Keep the input free until those startups can be distinguished.
        if b["move"]==9 and s.get("approaching"):
            return INPUT_DELAY+1
        if b["move"]==5 and 0<=b.get("move_frame",-1)<=4 and gap(s)<=1.05:
            return INPUT_DELAY
    if b["id"]==GUILE_ID and phase in ("react","after_block","approach_check"):
        if action=="rush_low" and b["move"]==5 and gap(s)>POKE_RANGE:
            return INPUT_DELAY  # Let Guile leave crouch before paying for parry.
        if b["move"] in (4,13) and (action=="standing_medium" or
                action=="intercept" and a["move"]!=9) and 1.1<=gap(s)<=1.48:
            return INPUT_DELAY+1  # Guile switched to 2MP on ticks 1-3.
    if (b["id"]==GUILE_ID and action=="intercept" and phase in ("react","after_block","approach_check")
            and b["move"] in (5,8,9) and CLOSE<gap(s)<=POKE_RANGE):
        if b["move"]==9 and s.get("approaching") and .98<=gap(s)<=1.12:
            # Guile switched from walking to either throw 3-4 frames later.
            return INPUT_DELAY+4
        return INPUT_DELAY  # Guile started 2MP one or two frames after the decision.
    if b["id"]==JP_ID and phase in ("react","after_block","approach_check"):
        # Hold guard briefly before buffering an unconfirmed poke.
        distance=gap(s)
        jp_back=8 if b["x"]>a["x"] else 4
        crouch_block=b.get("input_bits")== (jp_back|2)
        if (action=="intercept" and CLOSE<distance<=POKE_RANGE
                and (b["move"] in (4,5,17) and crouch_block
                     or b["move"]==9 and s.get("approaching") and phase=="react")):
            # At these gaps JP started a jab or switched to block within
            # seven ticks of the poke decision.
            return 7
        if (action=="standing_medium" and POKE_RANGE<distance<=1.48
                and (b["move"]==5 and crouch_block or b["move"]==13 and distance>1.4)):
            return 7
        if (action in RUSH_OPENERS and POKE_RANGE<distance<=2.4 and a["move"]==b["move"]==5
                and 0<=b.get("move_frame",-1)<INPUT_DELAY and b["drive"]>=2):
            # JP retreated on tick five, then grabbed Mai's parry recovery.
            return 6
        if (action=="standing_medium" and POKE_RANGE<distance<=1.48 and b["move"] in (5,13)
                and (a["move"]!=9 or a.get("move_frame",0)<=INPUT_DELAY+1)):
            return 4
        if action=="intercept" and 1.0<distance<=POKE_RANGE:
            if (b["move"] in (4,13,17) or b["move"]==9
                    and (distance>=1.3 or phase=="after_block" and s.get("approaching"))):
                return 4
    if (b["id"]==RYU_ID and action=="intercept" and phase in ("react","approach_check","after_block")
            and b["move"]==9 and s.get("approaching") and CLOSE<gap(s)<=POKE_RANGE):
        # Ryu switched to 2MK one tick after both tip-range checks.
        if ryu_low_life_lead(s) or (gap(s)>1.2 and 0<=b.get("move_frame",-1)<=5):
            return INPUT_DELAY
    if (b["id"]==DHALSIM_ID and action=="intercept" and phase in ("react","after_block")
            and a["move"]==9 and b["move"]==13 and 1.15<gap(s)<=POKE_RANGE):
        return INPUT_DELAY
    if b["id"]==C_VIPER_ID and phase in ("react","after_block"):
        # In each of the four clipped pokes, Viper started 5MK one tick later.
        if (action=="intercept" and s.get("approaching") and b["move"] in (5,9)
                and .98<gap(s)<=POKE_RANGE):
            return 2
        if (action=="standing_medium" and b["move"]==5
                and POKE_RANGE<gap(s)<=NORMALS[C_VIPER_ID,606].reach):
            return 2
    if b["id"]==SAGAT_ID:
        if (action=="heavy" and phase=="approach_check" and cornered(s) and s.get("approaching")
                and b["move"]==9 and POKE_RANGE<gap(s)<=1.43):
            return INPUT_DELAY  # 2HP began one tick after the heavy decision.
        if (action=="standing_medium" and phase in ("react","after_block")
                and b["move"]==13 and POKE_RANGE<gap(s)<=NORMALS[SAGAT_ID,627].reach):
            return INPUT_DELAY  # Sagat can stop walking back and check with 5LK or 2MP.
        if (action in ("standing_medium","heavy") and phase in ("react","after_block") and b["move"]==5
                and POKE_RANGE<gap(s)<=NORMALS[SAGAT_ID,627].reach):
            if b["sa"]>=3 and a["drive"]<=DRIVE_RESERVE:
                return INPUT_DELAY+1
            if a["move"]==9:
                return INPUT_DELAY  # Sagat started 5LK 1-2 ticks into Mai's walk-up poke.
        if (action=="intercept" and phase in ("react","approach_check","after_block")
                and b["move"]==9 and s.get("approaching") and 0<=b.get("move_frame",-1)<=INPUT_DELAY
                and .98<gap(s)<=POKE_RANGE):
            return INPUT_DELAY  # Early walk into 2MP; a sustained walk can still be checked.
    if b["id"]==HONDA_ID and action=="intercept" and cornered(s):
        # At point blank Honda can go straight from crouch to Oicho without
        # moving forward. Keep Mai free to jump as she leaves wake-up.
        if (phase=="react" and a["move"]==b["move"]==5 and gap(s)<=1.05
                and 0<=a.get("move_frame",-1)<=1 and 0<=b.get("move_frame",-1)<=INPUT_DELAY):
            return INPUT_DELAY
        # Late in the walk-in Honda switched to 2MP one tick later. Earlier
        # walk-in checks (including a confirmed hit) should still fire immediately.
        if (phase=="approach_check" and s.get("approaching") and a["move"]==b["move"]==9
                and a.get("move_frame",-1)>=INPUT_DELAY and 1.15<gap(s)<=POKE_RANGE):
            return INPUT_DELAY
    # The three Oicho catches in round 262 started 1–3 frames after Mai
    # buffered 2MK. Once it is buffered, an up input cannot take it back.
    if (b["id"]==HONDA_ID and action=="intercept" and phase in ("react","after_block","approach_check")
            and s.get("approaching") and CLOSE<gap(s)<=POKE_RANGE
            and (b["move"]==5 and 0<=b.get("move_frame",-1)<=1 or
                 a["move"]==39 and b["move"]==9 and b.get("move_frame",-1)==0)):
        return INPUT_DELAY
    # At point-blank range Honda went from crouch to Oicho two frames after
    # an intercept was buffered as Mai left blockstun.
    if (b["id"]==HONDA_ID and action=="intercept" and phase=="after_block"
            and 150<=a["move"]<180 and b["move"]==5 and 0<=b.get("move_frame",-1)<=2
            and CLOSE<gap(s)<=1.05):
        return INPUT_DELAY
    if b["id"]==HONDA_ID and b["move"]==9 and s.get("approaching"):
        # Honda switched from walking to 619/901 or Oicho within three frames.
        if action=="heavy" and phase=="approach_check" and cornered(s) and POKE_RANGE<gap(s)<=1.43:
            if b.get("move_frame")==5 and a["move"]==5 and a.get("move_frame",0)<=1:
                return 5  # Honda crouched on frame 3 and started Oicho on frame 5.
            if b.get("move_frame",0)<=4:
                return INPUT_DELAY
        if action=="intercept" and phase=="after_block" and 1.15<gap(s)<=POKE_RANGE:
            return INPUT_DELAY
    if (action=="heavy" and phase=="approach_check" and b["id"]==CHUN_LI_ID
            and cornered(s) and POKE_RANGE<gap(s)<=1.43):
        # Her 2MK and Swift Thrust started 1-2 frames after the decision.
        # Keep the immediate heavy when she is stationary and a DRC is funded.
        if b["move"] in (9,13) or not combo_funded(s,3):
            return 2
    if action!="intercept" or phase not in ("react","after_block","approach_check"):
        return 0
    if b["id"]==CHUN_LI_ID and (back_near_wall(s) or 0<=a.get("move_frame",-1)<=INPUT_DELAY):
        # Chun-Li also checked Mai in midfield just as Mai started moving.
        if ((b["move"]==9 and s.get("approaching") and 1.1<gap(s)<=POKE_RANGE)
                or 1.15<gap(s)<=POKE_RANGE and (b["move"]==13
                    or b["move"]==5 and 0<=b.get("move_frame",-1)<=INPUT_DELAY)):
            return INPUT_DELAY
    if b["id"]!=JURI_ID or not 1.15<gap(s)<=POKE_RANGE:
        return 0
    # A walk into Juri's crouch transition, or her first steps toward Mai's wall.
    if b["move"]==4 and a["move"]==9:
        return 2
    if (b["move"]==9 and s.get("approaching") and back_near_wall(s)
            and 0<=b.get("move_frame",-1)<=NORMALS[MAI_ID,623].startup):
        return 2
    return 0


def risky_juri_poke(s):
    a,b=s["p1"],s["p2"]
    if (b["id"]!=JURI_ID or not 0<b["move"]<17 or max(a["y"],b["y"])>.12
            or a["combo"] or b.get("hitstun",0) or b.get("blockstun",0)
            or s.get("fan_in_flight") or s.get("rush_path")):
        return False
    distance=gap(s)
    # Keep throw tech available when Juri walks onto Mai's guard or the two
    # forward walks will close the remaining gap during input latency.
    toward=8 if a["x"]<b["x"] else 4
    back=4 if toward==8 else 8
    if (a["move"]==9 and a.get("input_bits")==toward and b["move"]==5
            and b.get("input_bits")== (toward|2) and not s.get("approaching")
            and CLOSE<distance<=JURI_THROW_REACH):
        return True
    if b["move"]==9 and b.get("input_bits")==back and s.get("approaching"):
        # A fresh walk at tip range is a poor read for a buffered starter.
        # With the wall behind Mai, wait through her input delay and 2MK startup.
        walk_frame = b.get("move_frame")
        if 1.25<distance<=1.43 and walk_frame is not None:
            wait_frames = INPUT_DELAY
            if back_near_wall(s):
                wait_frames += NORMALS[MAI_ID,623].startup
            if 0<=walk_frame<=wait_frames:
                return True
        our_input=a.get("input_bits") or 0
        if distance<=JURI_THROW_REACH and our_input&back:
            return True
        if (a["move"]==9 and our_input==toward and JURI_THROW_REACH<distance<=JURI_THROW_REACH+.20
                and b.get("move_frame",0)>=4):
            return True
    if .94<distance<=POKE_RANGE and b["life"]<=1000 and a["life"]>b["life"]:
        return True
    if b["move"]==13 and b.get("input_bits")==toward and not s.get("approaching"):
        # Juri is walking away. A blocked 2MK after Mai's guard recovery
        # gave Juri a punish. At the wall a tip-range heavy also lost to 5MK.
        if 1.2<=distance<=POKE_RANGE or POKE_RANGE<distance<=1.43 and cornered(s):
            return True
        if (CLOSE<distance<=POKE_RANGE and back_near_wall(s)
                and 120<=a["move"]<190 and a.get("blocked_move",-1)>=0):
            return True
    if not cornered(s):
        return False
    # At the wall Juri checked the heavy starter with 5MK. At low Drive
    # a neutral 2MK whiff gave her time to punish before Mai could block.
    return (POKE_RANGE<distance<=1.43 and b.get("move_frame",0)<3
            or 1.1<distance<=POKE_RANGE and a["drive"]<DRIVE_RESERVE and not s.get("approaching"))


def risky_neutral_poke(s,phase=None):
    b=s["p2"]
    if b["id"]==CAMMY_ID:
        a=s["p1"]
        # Cammy walked into crouching 2MK and blocked, or interrupted its startup.
        # Mai's moving checks against the same walk converted at midrange.
        return (a["move"]==5 and b["move"]==9 and s.get("approaching")
                and CLOSE<gap(s)<=POKE_RANGE and not a["combo"]
                and not b.get("hitstun",0) and not b.get("blockstun",0)
                and not s.get("fan_in_flight") and not s.get("rush_path"))
    if b["id"]==DEE_JAY_ID and phase=="after_block" and s["p1"].get("blocked_move")==991:
        back=8 if b["x"]>s["p1"]["x"] else 4
        # After Funky Slicer, 2MK at 1.257 was blocked and punished by 2MP.
        # The same opening at .825 converted. Keep the close-range turn.
        return (1.04<gap(s)<=POKE_RANGE and b["move"]==5 and b.get("input_bits")==(back|2)
                and not s["p1"]["combo"] and not b.get("hitstun",0) and not b.get("blockstun",0)
                and not s.get("rush_path") and not s.get("fan_in_flight"))
    if b["id"]==AKUMA_ID:
        back=8 if b["x"]>s["p1"]["x"] else 4
        return (b["move"]==5 and b.get("input_bits")==(back|2)
                and NORMALS[AKUMA_ID,614].reach<=gap(s)<=1.48 and not s["p1"]["combo"]
                and not b.get("hitstun",0) and not b.get("blockstun",0)
                and not s.get("rush_path") and not s.get("fan_in_flight"))
    if b["id"]==GUILE_ID:
        back=8 if b["x"]>s["p1"]["x"] else 4
        distance=gap(s)
        if (not CLOSE<distance<=POKE_RANGE or s["p1"]["combo"] or b.get("hitstun",0)
                or s.get("rush_path") or s.get("fan_in_flight")):
            return False
        if b["move"]==9 and s.get("approaching") and .98<=distance<=1.12:
            return True  # Keep the throw input available during the walk-in.
        return (b.get("input_bits")==(back|2) and
                (b["move"] in (4,5) and distance<=.95 or b["move"]==5 and
                 (b.get("move_frame",0)>=8 or 1.1<=distance and s.get("approaching"))))
    if b["id"]==JP_ID:
        # JP also punished two blocked 2MKs while Mai was still recovering.
        # He was already crouch-blocking at both decisions.
        back=8 if b["x"]>s["p1"]["x"] else 4
        a=s["p1"]
        toward_mai=4 if back==8 else 8
        if (a["move"]==b["move"]==9 and a.get("input_bits")==back and b.get("input_bits")==toward_mai
                and s.get("approaching") and CLOSE<gap(s)<=1.30 and not a["combo"]
                and not s.get("pending_input") and not s.get("rush_path") and not s.get("fan_in_flight")):
            return True
        return (b["move"]==5 and b.get("move_frame",0)>=7 and b.get("input_bits")== (back|2)
                and CLOSE<gap(s)<=1.48 and not s.get("approaching")
                and not s["p1"]["combo"] and not b.get("hitstun",0)
                and not s.get("pending_input") and not s.get("rush_path") and not s.get("fan_in_flight"))
    if b["id"]==CHUN_LI_ID:
        # Movement can close the last fraction of a unit during input latency.
        # Leave the throw button available when Chun-Li walks into this range.
        return (s.get("approaching") and CLOSE<gap(s)<=1.10
                and (b["move"]==9 or b["move"]==5 and 0<=b.get("move_frame",-1)<=INPUT_DELAY)
                and b["y"]<=.12 and s["p1"]["y"]<=.12 and not s["p1"]["combo"]
                and not s.get("rush_path") and not s.get("fan_in_flight"))
    return risky_mirror_poke(s) or risky_juri_poke(s)


def risky_mirror_poke(s):
    a,b=s["p1"],s["p2"]
    if (b["id"]!=MAI_ID or b["sa"]<2.9 or not 0<b["move"]<17
            or max(a["y"],b["y"])>.12 or a["combo"] or b.get("hitstun",0)
            or s.get("rush_path") or s.get("fan_in_flight")):
        return False
    # 2MP punished blocked 2MK at this spacing. Outside 2MK range the
    # corner policy instead tried a slower heavy against a mobile opponent.
    distance=gap(s)
    return (1.04<distance<=1.43 and (distance<=NORMALS[MAI_ID,616].reach
            or distance>POKE_RANGE or not s.get("approaching")))


def can_walk_under(s):
    a,b = s["p1"],s["p2"]
    return (cornered(s) and 34<=b["move"]<=42 and b["y"]>=1.75 and gap(s)<=.72
            and a["move"]<200 and not locked(s) and not defending(s)
            and not a.get("blockstun",0) and not a.get("stop",0) and not b.get("stop",0)
            and not b.get("hitstun",0) and not s.get("rush_path"))


class WalkThrow:
    def __init__(self,start):
        self.start = start
        self.sent = None

    def step(self,s):
        toward = forward(s)
        back = "left" if toward == "right" else "right"
        if self.sent is not None:
            if s["frame"] - self.sent < 3:
                return self.buttons
            return recovery_guard(s) if s["frame"] - self.sent < 12 else None
        if (toward != forward(self.start) or not approach_throw(s)
                or s["frame"] - self.start["frame"] >= 24):
            return None
        if throw_open(s):
            self.sent = s["frame"]
            self.buttons = (back,"throw") if cornered(s) else ("throw",)
            return self.buttons
        return (toward,) if gap(s) > THROW_REACH else recovery_guard(s)


class FanCast:
    def __init__(self,action):
        self.action = action
        self.start = None
        self.sent = None
        self.seen = None

    def step(self,s):
        a,b = s["p1"],s["p2"]
        frame = s["frame"]
        if self.start is None:
            self.start = frame
        if b["id"]==JP_ID and self.sent is None and not fan_setup(s,self.action):
            return None
        od = self.action in ("od_fan","double_fan")
        expected = OD_FAN_MOVES if od else FAN_MOVES-OD_FAN_MOVES
        threatened = (b["y"]>.12 or 32<=b["move"]<=42 or ground_threat(s,"react")
                      or s.get("rush_path") or s.get("fan_danger") or s.get("ingrid_projectile_guard"))
        if defending(s) or a["y"]>.12 or threatened:
            return None
        if frame-self.start<2:
            return ()
        if self.sent is None:
            self.sent = frame
        if a["move"] in expected:
            if self.seen is None:
                self.seen = frame
        elif self.seen is not None or frame-self.sent>=12 or a["move"]>=600:
            return None
        if self.action in ("fan","od_fan"):
            if frame-self.sent>=3:
                return () if self.seen is None else None
        elif self.seen is not None:
            # Use game frames so hitstop and rendering delays do not shorten a hold.
            release = 48 if od else 32
            if a.get("move_frame",0)>=release or frame-self.seen>90:
                return None
        return ("assist","special") if od else ("special",)


def poke_window(s,phase):
    a,b = s["p1"],s["p2"]
    if phase in ("startup_check","input_check"):
        return startup_check(s)=="intercept"
    if phase.startswith("rush_") and phase != "rush_followup":
        return s.get("rush_path")==phase and "intercept" in rush_options(s)
    if phase == "punish":
        return punish_action(s,s.get("recent_block",False)) == "intercept"
    if risky_neutral_poke(s,phase):
        return False
    return (CLOSE < gap(s) <= POKE_RANGE and not defending(s) and not locked(s)
            and not a.get("blockstun",0) and a["move"] < 200
            and b["y"] <= 0.12 and not b.get("stop",0) and not b.get("hitstun",0)
            and (0 < b["move"] < 20 or safe_punish(s,phase)))


def jab_window(s):
    a,b = s["p1"],s["p2"]
    until = s.get("frames_to_contact",0)
    if b["id"]==13 and b["move"] in AKI_STARTUP:
        until = min(until,AKI_STARTUP[b["move"]]-1-b.get("move_frame",0))
    return (until >= 7 and gap(s) <= 0.84 and b["y"] <= 0.12
            and not defending(s) and not a.get("blockstun",0) and not b.get("stop",0))


def startup_check(s):
    a,b = s["p1"],s["p2"]
    prediction = s.get("predicted_startup") if s.get("pending_input") else None
    move = prediction or b["move"]
    first = AKI_STARTUP.get(move) if b["id"]==13 else None
    known = NORMALS.get((b["id"],move)) if s.get("known_normal") or prediction else None
    if first is None and known is not None:
        first = known.startup
    learned = first is None
    if learned:
        contact = s.get("predicted_contact_frame" if prediction else "first_contact_frame")
        if not 600<=move<650 or contact is None:
            return None
        first = contact-1
    if (not (a["move"]<200 or 500<=a["move"]<520)
            or a["y"]>.12 or b["y"]>.12 or a["combo"] or defending(s)
            or a.get("stop",0) or b.get("stop",0) or b.get("hitstun",0)
            or b.get("full_invuln",0)>0):
        return None
    mf = s["input_age"] if prediction else b.get("move_frame",-1)
    if mf<0:
        return None
    first -= 1
    observed = s.get("predicted_contact_frame") if prediction else s.get("first_contact_frame")
    frames = min(first,observed if observed is not None else first)-mf-max(
        a.get("blockstun",0),INPUT_DELAY+s.get("read_lag_frames",0))
    if learned and gap(s)<=.84 and frames>=6:
        return "interrupt_jab"
    # Include one input frame of margin; the available frames already exclude first contact.
    if gap(s)<=.98 and frames>=5:
        return "quick_punish"
    if gap(s)<=1.07 and frames>=7:
        return "medium"
    if CLOSE<gap(s)<=POKE_RANGE and frames>=8:
        return "intercept"
    return None


def startup_interrupted(move,events,*,fighter=13):
    normal=NORMALS.get((fighter,move))
    first=AKI_STARTUP.get(move) if fighter==13 else None
    if first is None:
        if normal is None:
            return False
        first=normal.startup
    for before,after in zip(events,events[1:]):
        detail = before[11] if len(before)>11 else None
        mf = detail.get("target_frame") if isinstance(detail,dict) else None
        elapsed = after[0]-before[0]
        if (isinstance(mf,int) and before[2]==move and 0<=mf and mf+elapsed<first-1
                and 0<elapsed<=2 and after[9]>before[9] and after[6]<before[6]
                and 200<=after[2]<350):
            return True
    return False


def take_turn(s):
    a,b = s["p1"],s["p2"]
    if (b["id"],b["move"])==(HONDA_ID,908):
        stun=a.get("blockstun",0)
        advantage=remaining(b)-max(stun,INPUT_DELAY-1+s.get("read_lag_frames",0))
        if (a.get("blocked_move") in HONDA_HEADBUTTS and 150<=a["move"]<180
                and remaining(a)<=3 and 0<=stun<=2 and not s.get("burnout")
                and not defending(s) and not a["combo"] and not b.get("hitstun",0)
                and not a.get("stop",0) and not b.get("stop",0) and not b.get("full_invuln",0)
                and max(a["y"],b["y"])<=.12 and 0<advantage<=3):
            if gap(s)<=.94:
                return "quick_punish"
            if advantage==3 and gap(s)<=POKE_RANGE:
                return "intercept"
        return None
    path = s.get("rush_path")
    known=NORMALS.get((b["id"],b["move"])) if s.get("known_normal") else None
    if (not (known or b["id"]==13 and 600<=b["move"]<650) or not s.get("recent_block")
            or a.get("blocked_move")!=b["move"]
            or path and (path.count("/")<2 or remaining(b)>6)
            or a.get("blockstun",0)>2 or defending(s) or locked(s) or a.get("stop",0)
            or b.get("stop",0) or max(a["y"],b["y"])>.12 or gap(s)>.94):
        return None
    first,disadvantage = ((known.startup+known.active-1,-known.on_block) if known
                          else AKI_RECOVERY.get(b["move"],(0,0)))
    if s.get("burnout"):
        disadvantage -= 4
        if not known or path or remaining(b)<=max(a.get("blockstun",0),INPUT_DELAY+s.get("read_lag_frames",0)):
            return None
    if (1<=disadvantage<=3 and b.get("move_frame",0)>=first
            and remaining(b)>a.get("blockstun",0)):
        return "quick_punish"
    return None


def rush_check(s):
    a,b = s["p1"],s["p2"]
    if (not s.get("rush_path") or not (a["move"]<200 or 500<=a["move"]<520)
            or defending(s) or a.get("blockstun",0) or a.get("stop",0) or a["combo"]
            or max(a["y"],b["y"])>.12 or b.get("stop",0) or b.get("hitstun",0)
            or b.get("full_invuln",0)):
        return None
    distance = gap(s)
    lag = s.get("read_lag_frames",0)
    if s["rush_path"]=="rush_raw" and b["move"]==RUSH_MOVES.get(b["id"],(None,None))[0]:
        mf = b.get("move_frame",-1)
        if 0<=mf<=3 and lag<=1:
            if distance<=.84:
                return "interrupt_jab"
            if distance<=POKE_RANGE:
                return "intercept"
        speed = s.get("rush_closing",0)
        if speed>0 and lag<=1 and 12<=mf<=16:
            # Project only ongoing dash travel. Freeze and retreat give zero speed.
            if distance<=1.15 and distance-3*speed<=.94:
                return "quick_punish"
            reach = POKE_RANGE if (b["id"] in (JURI_ID,GUILE_ID)
                                   or b["id"]==LUKE_ID and s.get("burnout")) else 1.8
            if distance<=reach and distance-5*speed<=1.30 and mf<=14:
                return "intercept"
    elif s["rush_path"]=="rush_cancel" and b["move"]==RUSH_MOVES.get(b["id"],(None,None))[1]:
        if distance<=.94 and 0<=b.get("move_frame",-1)<=2 and b["move_frame"]+INPUT_DELAY+lag+4<=9:
            return "quick_punish"
    elif "/" in s["rush_path"]:
        window = s.get("rush_to_contact",0)-INPUT_DELAY-lag
        if b["id"]==13 and b["move"] in AKI_STARTUP:
            window = min(window,AKI_STARTUP[b["move"]]-1-b.get("move_frame",0)-INPUT_DELAY-lag)
        normal=NORMALS.get((b["id"],b["move"]))
        if b["id"] in (JURI_ID,GUILE_ID,LUKE_ID) and normal:
            window=min(window,normal.startup-1-b.get("move_frame",0)-INPUT_DELAY-lag)
        if window>=5 and distance<=.94:
            return "quick_punish"
        if window>=8 and CLOSE<distance<=POKE_RANGE:
            return "intercept"
    return None


def rush_options(s):
    a,b = s["p1"],s["p2"]
    guard = "stand_guard" if b["y"]>0.15 or (b["id"],b["move"])==(13,667) else "guard"
    choices = {guard:1}
    stance = mai_strike_guard(s)
    if stance:
        choices = {stance:1}
    elif (guard=="guard" and "/" in (s.get("rush_path") or "") and
            not (b["id"]==13 and b["move"] in (629,630,634,637))):
        choices = {"guard":8,"stand_guard":2}
    check = startup_check(s)
    if check:
        return {check:1}
    if (defending(s) or locked(s) or a.get("blockstun",0) or a.get("stop",0)
            or b.get("stop",0) or a["combo"] or b.get("hitstun",0) or b["y"]>0.15):
        return choices
    if b["id"]==13 and b["move"] in AKI_RECOVERY:
        punish = punish_action(s,s.get("recent_block",False))
        if punish:
            return {punish:1}
    elif (s.get("recent_block") and 600 <= b["move"] < 650 and b.get("move_frame",0)>=16
            and b["move"] == a.get("blocked_move")):
        punish = punish_action(s,True)
        if punish:
            return {punish:1}
    check = rush_check(s)
    return {check:1} if check else choices


def contact_parry(s):
    a,b=s["p1"],s["p2"]
    if (b["id"],b["move"])==(BLANKA_ID,873):
        # At close approach these guard motions started 3-5 frames before contact.
        # The same roll first reached Mai at motion frame 25 or 32 depending on spacing.
        proximity_guard=(a["move"] in (150,171) and a.get("move_frame")==0 and 19<=b.get("move_frame",-1)<=29)
        # On the longer roll Mai was still walking back at 1.805 on frame 30.
        # At frame 31 the gap was 1.525 and only three ticks remained.
        late_roll=(b.get("move_frame")==30 and a["move"]==13 and back_near_wall(s)
                   and 1.70<=gap(s)<=1.90 and s.get("parry_lead",INPUT_DELAY) in (3,4))
        # These rolls contacted around .8 apart. Relative travel includes Mai
        # walking towards or away from the ball before proximity guard starts.
        closing=s.get("blanka_roll_closing",0)
        lead=s.get("parry_lead",INPUT_DELAY)
        projected=(20<=b.get("move_frame",-1)<=32 and a["move"] in (5,9,13,150,171)
                   and lead in (3,4) and 0<closing<=.32 and lead*closing<=gap(s)-.8<=(lead+1.25)*closing)
        if ((projected or (proximity_guard or late_roll) and (back_near_wall(s) or a["drive"]<=2))
                and gap(s)<=2.5
                and a["drive"]>.5+RUSH_PARRY_DRAIN and not s.get("burnout") and not defending(s) and not a["combo"]
                and not a.get("blockstun",0) and not a.get("stop",0) and not b.get("stop",0)
                and not b.get("hitstun",0) and a["y"]<=.12 and s.get("read_lag_frames",0)==0):
            return "timed_parry"
        return None
    if b["id"]==GUILE_ID and a["drive"]<=GUILE_PARRY_FLOOR:
        return None
    if b["id"]==AKUMA_ID and a["drive"]<=AKUMA_PARRY_FLOOR:
        return None
    if b["id"]==JP_ID and b["move"]==958:
        # Far heavy Triglav repeatedly made first contact on motion frame 21.
        lag=s.get("read_lag_frames",0)
        lead=s.get("parry_lead",INPUT_DELAY)
        until=21-b.get("move_frame",-1)-lag
        if (0<=lag<=1 and max(1,lead-1)<=until<=lead+1 and 3.8<=gap(s)<=4.91
                and .75<=a["drive"]<=2 and not s.get("burnout")
                and not s.get("jp_ghost_pending") and s.get("jp_spike_in",999)>8+lag
                and 0<a["move"]<200 and not a["combo"] and not defending(s)
                and not a.get("blockstun",0) and not b.get("hitstun",0)
                and not b.get("blockstun",0) and max(a["y"],b["y"])<=.12
                and not a.get("stop",0) and not b.get("stop",0)):
            return "timed_parry"
        return None
    if (b["id"]==HONDA_ID and b["move"] in HONDA_HEADBUTTS
            and a["drive"]>.5 and not s.get("burnout")
            and 0<=s.get("read_lag_frames",0)<=1
            and 0<a["move"]<200 and a.get("blockstun",0)<=2 and not a["combo"]
            and max(a["y"],b["y"])<=.12 and not a.get("hitstun",0)
            and not b.get("hitstun",0) and not a.get("stop",0) and not b.get("stop",0)):
        # Paired frame and distance windows observed 3–4 frames before contact.
        # Distance alone also matches headbutts already about to hit.
        frame=b["move_frame"]+s.get("read_lag_frames",0)
        distance=gap(s)
        # Close headbutts already reach Mai on the first active frame.
        # Honda's X stays still through startup, so "approaching" can expire.
        close_start=(b["move"]==900 and frame==6 and 1.28<=distance<=1.36 or
                     b["move"]==902 and 10<=frame<=11 and 1.26<=distance<=1.34)
        if close_start:
            return "timed_parry"  # Headbutts are high strikes; use standing back for the freeze.
        if not s.get("approaching"):
            return None
        if b["move"]==900:
            ready=(6<=frame<=7 and 1.27<=distance<=1.36 or 9<=frame<=10 and 1.4<=distance<=1.49
                   or 10<=frame<=12 and 1.55<=distance<=1.68)
        elif b["move"]==901:
            ready=(8<=frame<=9 and 1.28<=distance<=1.35 or 10<=frame<=12 and 1.50<=distance<=1.72
                   or frame==12 and 1.72<distance<=1.84)
        else:
            ready=14<=frame<=15 and 1.65<=distance<=2.0
        if ready:
            return "timed_parry"
    data=NORMALS.get((b["id"],b["move"]))
    # The released punch (638) drained Drive at frame 15 in 23 blocks.
    # The preceding charge (637) has variable duration.
    released=(b["id"],b["move"])==(ZANGIEF_ID,638)
    learned=(data is None and 600<=b["move"]<650 and s.get("frames_to_contact",0)>0)
    if not released and not learned and (data is None or not s.get("known_normal")):
        return None
    if (not 0<a["move"]<200 or a["combo"]
            or defending(s) or a.get("blockstun",0) or a.get("stop",0) or b.get("stop",0)
            or b.get("hitstun",0) or b.get("blockstun",0)
            or max(a["y"],b["y"])>.12 or a["drive"]<=.5 or s.get("burnout")
            or gap(s)>(1.85 if released else POKE_RANGE if learned else data.reach)
            or s.get("read_lag_frames",0)>2):
        return None
    if b.get("move_frame",-1)<0:
        return None
    until=s["frames_to_contact"] if learned else (15 if released else data.startup-1)-b["move_frame"]
    until-=s.get("read_lag_frames",0)
    lead = s.get("parry_lead",INPUT_DELAY)
    if (b["id"],b["move"])==(CAMMY_ID,606) and until<max(INPUT_DELAY,lead):
        return None  # Two ticks before 5HP hit, the parry input arrived too late.
    if max(1,lead-1)<=until<=lead+1 or released and until==lead+2:
        return "timed_parry_low" if data and data.guard=="low" else "timed_parry"
    return None


def parry_punish(s):
    a,b=s["p1"],s["p2"]
    if b["id"]==RYU_ID and b["move"]==936:
        return None
    if (not s.get("parried_move") or s["parried_move"]!=b["move"] or locked(s)
            or defending(s) or a.get("stop",0) or b.get("stop",0) or a["combo"]
            or b.get("full_invuln",0) or max(a["y"],b["y"])>.12
            or not (0<a["move"]<200 or 480<=a["move"]<=489)):
        return None
    if b["id"]==DHALSIM_ID:
        # On thaw Mai already connected with 2MK at 1.13 and heavy at 1.38.
        punish=punish_action(s,False)
        if punish:
            return punish
    free=remaining(b)-max(INPUT_DELAY+s.get("read_lag_frames",0),remaining(a) if a["move"]>=480 else 0)
    if free>=10 and gap(s)<=1.43:
        return "heavy"
    if free>=6 and gap(s)<=1.04:
        return "medium"
    if free>=4 and gap(s)<=.94:
        return "quick_punish"
    return None


def next_rush_path(path,fighter,move):
    pair = RUSH_MOVES.get(fighter,())
    if move in pair:
        return "rush_raw" if move==pair[0] else "rush_cancel"
    if path and (600<=move<739 or 900<=move<1200):
        parts = path.split("/")
        return "/".join([parts[0],*parts[1:][-2:],str(move)])
    return None


def sa3_window(s, phase):
    a,b = s["p1"],s["p2"]
    if b["id"]==MAI_ID and b["move"]==620 and 0<=b.get("move_frame",-1)<=4:
        # SA3 invulnerability starts only once the input can take effect.
        delay=max(a.get("blockstun",0),INPUT_DELAY+s.get("read_lag_frames",0))
        if b["move_frame"]+delay>4:
            return False
    return (a["sa"] >= 3 and not defending(s) and b["y"] <= 0.15 and gap(s) <= 0.9
            and (safe_punish(s,phase) or b["id"]!=13 and 600 <= b["move"] < 650 and 0 <= b.get("move_frame",-1) <= 4))


def sa2_finish_window(s):
    a,b = s["p1"],s["p2"]
    if (not 0<b["life"]<=1000 or a["sa"]<2 or not 1.43<gap(s)<=2.5
            or defending(s) or locked(s) or a["y"]>0.12 or b["y"]>0.12
            or a["move"]>=200 or a.get("blockstun",0) or b.get("stop",0)
            or s.get("recent_block") or s.get("rush_path")):
        return False
    first = AKI_RECOVERY.get(b["move"]) if b["id"]==13 else None
    if (b["id"],b["move"])==(MARISA_ID,MARISA_HEAVY_FOLLOWUP):
        return (marisa_recovery(b["move"])[0]<=b["move_frame"]<=45-18 and remaining(b)>=18
                and not (a.get("blocked_move")==b["move"] and 120<=a["move"]<190))
    whiff = (600<=b["move"]<650 and b.get("move_frame",0)>=max(18,s.get("first_contact_frame",10)+6)
             or b["move"] in (715,717) and b.get("move_frame",0)>=10)
    return bool(whiff and remaining(b)>=18 and (not first or b["move_frame"]>=first[0]))


def sa3_started(events):
    return (any(e[1] in (1233,1234,1237,1238) for e in events)
            and max(e[4] for e in events) - min(e[4] for e in events) >= 2.9)


def combo_bests(db,fighter=None,move=None,round_id=None):
    best={}
    rows=db.execute("""SELECT id,round_id,action,before_json,events_json,confirmed_damage,max_hits
            FROM combo_routes JOIN exchanges ON id=exchange_id
            WHERE confirmed_damage>0 AND max_hits>=2 AND (? IS NULL OR fighter=?)
            AND (? IS NULL OR move=?) AND (? IS NULL OR round_id=?) ORDER BY confirmed_damage DESC,id""",
            (fighter,fighter,move,move,round_id,round_id))
    for eid,rid,action,raw,log,damage_done,hits in rows:
        start=json.loads(raw)
        if start["p1"]["combo"]:
            continue
        labels=set()
        supers_hit=set()
        peak=total=0
        previous_hp=start["p2"]["life"]
        moves=[]
        for e in json.loads(log):
            if len(e)<10 or e[9]<peak:
                break
            if e[9]:
                if e[6]>previous_hp:
                    break
                total+=previous_hp-e[6]
                peak=e[9]
                if e[1]>=600 and (not moves or moves[-1]!=e[1]):
                    moves.append(e[1])
                if e[1]>=1200:
                    label=("SA1" if e[1] in (1200,1204) else "SA2" if e[1] in (1219,1225)
                           else "SA3" if e[1] in (1233,1234,1235) else "CA" if e[1] in (1237,1238,1239)
                           else "unknown")
                    labels.add(label)
                    if e[6]<previous_hp:
                        supers_hit.add(label)
            previous_hp=e[6]
        if peak!=hits or total!=damage_done or "unknown" in labels or labels!=supers_hit:
            continue
        category="+".join(sorted(labels)) if labels else "no_SA"
        result=(damage_done,hits,eid,rid,action,tuple(moves))
        best.setdefault(category,result)
        if not labels and start["p1"]["sa"]<1:
            best.setdefault("no_bar",result)
    return best


def hit_during(events,moves,target_move=None):
    for before,after in zip(events,events[1:]):
        if (len(before)>9 and len(after)>9 and 0<=after[0]-before[0]<=2
                and after[1] in moves and after[9]>before[9] and after[6]<before[6]
                and (target_move is None or before[2]==target_move)):
            return True
    return False


def throw_result(events,sent,fighter=None):
    if not sent:
        return "走近後取消"
    pairs = {(e[1],e[2]) for e in events}
    if (321,320) in pairs or (320,321) in pairs:
        return "投技被拆"
    starters = {715,717}
    holds = {(720,721),(722,721),(724,725),(726,725),(730,731)}
    if fighter in (GUILE_ID,MANON_ID):
        holds.add((725,726))
    for prev,cur in zip(events,events[1:]):
        if ((prev[1],prev[2]) in holds or (cur[1],cur[2]) in holds) and prev[6]-cur[6] >= 100:
            return "摔中"
    if not any(e[1] in starters for e in events):
        return "已按投，未確認起手"
    if any(prev[5]-cur[5] >= 100 for prev,cur in zip(events,events[1:])):
        return "投技被打斷"
    return "已出投，未確認摔中"


def throw_defense_result(action,events,fighter=None):
    if fighter==MARISA_ID and action=="jump_grab":
        if any((e[1],e[2])==(966,965) for e in events):
            return "被構式指令投抓中"
        if any(len(e)>=13 and e[2]==964 and e[12]>=4 and e[11]>.12 for e in events):
            return "構式指令投期間已離地"
        return "已輸入跳躍，結果未確認"
    if action=="break_throw":
        if any((e[1],e[2]) in ((320,321),(321,320)) for e in events):
            return "確認拆投"
        def caught(e):
            return connected_normal_throw(e[1],e[2],fighter) or (e[1],e[2]) in ((721,722),(725,726))
        if any((caught(e) or caught(prev))
               and prev[5]-e[5]>=100 for prev,e in zip(events,events[1:])):
            return "普通投命中"
        return "已輸入拆投，結果未確認"
    if fighter==MANON_ID:
        if any((e[1],e[2]) in ((904,903),(917,916),(930,929),(943,942)) for e in events):
            return "指令投命中"
        jumped=None
        for e in events:
            if len(e)<13 or e[2] not in MANON_GRABS:
                jumped=None
                continue
            first,_=MANON_GRABS[e[2]]
            # Motion 33 is grounded prejump. Both heavy grabs stayed in
            # their whiff motion while Mai was still at zero height.
            if first<=e[12]<first+3 and (e[11]>.12 or e[1]==33 or 36<=e[1]<=38):
                jumped=e[2]
            if jumped==e[2] and e[12]>=first+3:
                return "確認跳開指令投"
        return "已輸入跳躍，結果未確認"
    if fighter==JP_ID:
        if any((e[1],e[2])==(1021,1017) for e in events):
            return "指令投命中"
        if any(len(e)>=13 and isinstance(e[11],(int,float)) and e[11]>.12 for e in events):
            return "觀測到舞跳起"
        return "已輸入跳躍，結果未確認"
    if fighter==HONDA_ID:
        for start in OICHO_START:
            if any((e[1],e[2])==(start+2,start+1) for e in events):
                return "大銀杏投命中"
        for start in OICHO_START:
            airborne=False
            for e in events:
                if len(e)<13 or e[2]!=start or e[12]<5:
                    airborne=False
                elif e[12]<=8 and (e[11]>.12 or e[1] in (36,37,38)):
                    airborne=True
                elif airborne and e[12]>=9:
                    return "確認跳開大銀杏投"
        return "已輸入跳躍，結果未確認"
    if fighter==ZANGIEF_ID:
        if any((e[1],e[2])==(927,926) for e in events):
            return "突進指令投命中"
        if any(len(e)>=13 and e[2]==ZANGIEF_RUNNING_GRAB and 22<=e[12]<=25 and e[11]>.12 for e in events):
            return "觀測到舞在突進投判定期間騰空"
        for start in SPD_START:
            if any(e[1]==start+2 and e[2] in (start+1,start+3) for e in events):
                return "螺旋打樁機命中"
            if any(len(e)>=13 and e[2]==start and 8<=e[12]<=22 and e[11]>.12 for e in events):
                return "觀測到舞跳起、螺旋打樁機抓空"
        if any(32<=e[1]<=38 for e in events):
            return "已進入起跳動作，抓空未確認"
        return "已輸入跳躍，結果未確認"
    if any((e[1],e[2])==(1002,1001) for e in events):
        return "指令投命中"
    airborne = any(len(e)>=13 and e[2]==1000 and 22<=e[12]<=25 and e[11]>.12 for e in events)
    whiff = any(len(e)>=13 and e[2]==1000 and e[12]>=26 for e in events)
    return "確認跳開指令投" if airborne and whiff else "已輸入跳躍，結果未確認"


class DriveExtension:
    """Confirmed normal -> cancel rush -> back heavy -> assist medium -> heavy
    Ryuuenbu -> light Shinobibachi. Advance on the game's own move and hit count."""
    def __init__(self,s,phase,finishes=False,*,starter_gap=None):
        a,b = s["p1"],s["p2"]
        link = (phase == "punish" and a["move"] == 616 and gap(s) <= 1.15
                and not (b["id"]==SAGAT_ID and b["move"] in (205,213))
                # Hitstop put both Manon punishes at .60. At .953 before the
                # starter, pushback let her block 5HP; the .808 link connected.
                and not (b["id"]==MANON_ID and b["move"]==213 and starter_gap is not None and starter_gap>.90)
                and b.get("hitstun",0)-remaining(a) >= 9)
        self.stage = "link_heavy" if link else "cancel"
        self.entered = s["frame"]
        self.hits = s["p1"]["combo"]
        self.motion_step = 0
        self.motion_frame = None
        self.rushed = False
        self.extra_cancel = False
        self.finishes = finishes
        self.medium_base = None
        self.medium_hits = None
        self.finisher_base = None
        self.super_frame = None
        self.super_motion = 0
        self.super_motion_frame = None
        self.super_direction = None
        self.cancel_released = None
        self.link_press = None
        self.target_press = None
        self.prefer_target_combo = False
        self.planned_ender = None
        self.double_rush = False
        self.drill = phase=="combo_drill" and s["mode"]==2
        self.fan_seen = False
        self.fan_flame = False
        self.jump_height = 0
        self.jump_hits = 0
        self.air_heavy_hit = False
        self.ryu_move = None
        self.juggle = None
        self.juggle_frames = 0
        self.juggle_sample = None

    def enter(self,stage,s):
        self.stage,self.entered = stage,s["frame"]

    def step(self,s):
        a = s["p1"]
        frame,move = s["frame"],a["move"]
        age = frame-self.entered
        back = "left" if forward(s) == "right" else "right"
        if self.stage=="charged_fan":
            if move in OD_FAN_MOVES:
                self.fan_seen=True
                if a.get("move_frame",0)<19:
                    return ("assist","special")
            elif not self.fan_seen:
                return ("assist","special") if move==605 and age<18 else None
            if age>100:
                return None
            if a["combo"]<=self.hits or move in OD_FAN_MOVES and remaining(a)>4:
                return ()
            self.jump_hits=a["combo"]
            self.enter("fan_jump" if self.fan_flame else "fan_heavy",s)
        if self.stage=="fan_jump":
            if self.jump_height>.12 and a["y"]<=.12:
                if not self.air_heavy_hit:
                    return None
                self.jump_hits=a["combo"]
                self.enter("fan_heavy",s)
            elif a["y"]>.12:
                if 650<=move<700 and a["combo"]>self.jump_hits:
                    self.air_heavy_hit=True
                self.jump_hits=a["combo"]
                descending=a["y"]<self.jump_height
                self.jump_height=max(self.jump_height,a["y"])
                return ("heavy",) if descending and a["y"]<=1.5 and gap(s)<=1.5 else ()
            elif frame-self.entered<8:
                return (forward(s),"up")
            else:
                return None
        if self.stage=="fan_heavy":
            if move==605 and a["combo"]>self.jump_hits:
                self.medium_hits=a["combo"]
                self.enter("heavy_ryu",s)
                age=0
            elif frame-self.entered<22 and gap(s)<=1.3 and s["p2"].get("hitstun",0)>0:
                if move!=605:
                    self.jump_hits=a["combo"]
                return ("assist","heavy") if (frame-self.entered)%4<2 else ("assist",)
            else:
                return None
        if self.stage == "link_heavy":
            if move == 605 and a["combo"] > self.hits:
                self.hits = a["combo"]
                self.enter("cancel",s)
                age = 0
            elif age > 60:
                return None
            elif (move == 616 and remaining(a) <= 4) or move < 100:
                if self.link_press is None:
                    self.link_press = frame
                return ("assist","heavy") if (frame-self.link_press)%5<3 else ("assist",)
            else:
                return ()
        if self.stage == "cancel":
            if move == 761:
                self.rushed = True
                self.enter("rush",s)
            else:
                spend_last=self.drill and self.double_rush and self.extra_cancel and a["drive"]>0 and not s.get("burnout")
                if not (spend_last or combo_funded(s,3,self.finishes)):
                    return None
                if not a.get("stop",0) and self.cancel_released is None:
                    self.cancel_released = frame
                if (age >= 30 or (self.cancel_released is not None
                                  and frame-self.cancel_released >= 9)):
                    return None
                return ("parry",) if age%6 < 3 else ()
        if self.stage == "rush":
            # At Honda's wall, neutral H (611) hits but pushes Mai to 1.51
            # before A-M can link. Back H already held range on the first dash.
            second_heavy=(self.double_rush and self.extra_cancel and abs(s["p2"]["x"])<WALL_NEAR
                          and s["p2"]["id"]!=SAGAT_ID)
            if second_heavy and move==611:
                # The second dash used neutral H. Verify its actual hit before linking A-M.
                self.enter("second_heavy",s)
            elif move == 643:
                self.enter("back_heavy",s)
            elif move == 761 and a.get("move_frame",0) < 5:
                return ()
            elif move==761 and frame-self.entered<=24 and gap(s)>1.30:
                return ()
            elif move==761 and frame-self.entered <= 24:
                if second_heavy:
                    return ("heavy",) if (frame-self.entered)%5<3 else ()
                return (back,"heavy") if (frame-self.entered)%5 < 3 else (back,)
            else:
                return None
        if self.stage in ("back_heavy","second_heavy"):
            if move == 616 and self.medium_base is not None:
                self.hits = self.medium_base
                self.enter("medium",s)
            elif (move==643 or self.stage=="second_heavy" and move==611) and a["combo"] > self.hits:
                first_contact = self.medium_base is None
                self.medium_base = a["combo"]
                # Measure before pushback. At .86, 4HK against a grounded 268
                # repeatedly ended beyond the 1.23 range of the medium link.
                if (self.planned_ender is None and move==643 and first_contact and a.get("move_frame",0)<=12 and
                        (self.prefer_target_combo or s["p2"]["y"]>.15 or s["p2"]["move"]==268 and gap(s)>=.85)):
                    self.enter("target_combo",s)
                    # Release the heavy used for the first kick before buffering the second.
                    return ()
                if remaining(a) <= 5 and gap(s)<=1.23:
                    return ("assist","medium") if remaining(a) >= 3 or frame%4<2 else ("assist",)
                return ()
            elif frame-self.entered > 55:
                return None
            else:
                # A short neutral gap can occur between the link's two moves.
                if (move < 100 and self.medium_base is not None and gap(s)<=1.23
                        and s["p2"].get("hitstun",0)>0):
                    return ("assist","medium") if frame%4<2 else ("assist",)
                return ()
        if self.stage=="target_combo":
            b=s["p2"]
            if ((move==645 or move<100) and a["combo"]>self.medium_base and b["y"]>.12
                    and abs(b["x"])>=WALL_NEAR and gap(s)<=1.35 and a["sa"]>=1
                    and (move!=645 or remaining(a)<=4)):
                if self.super_frame is None:
                    self.super_frame=frame
                return ("heavy","special") if (frame-self.super_frame)%5<3 else ()
            if move!=643 or a.get("move_frame",0)>18:
                return ()
            if frame<=self.entered:
                return ()
            if self.target_press is None:
                self.target_press=frame
            return ("heavy",) if (frame-self.target_press)%5<3 else ()
        if self.stage=="heavy_ryu":
            if move in (1027,1033):
                self.enter("ryuuenbu",s)
            elif move==605 and age<=15:
                if self.motion_frame!=frame:
                    self.motion_step+=1
                    self.motion_frame=frame
                return (("down",),("down",back),(back,"heavy"))[(self.motion_step-1)%3]
            else:
                return None
        if self.stage == "medium":
            if move in (1027,1033) or move in (1028,1034) and self.medium_hits is not None:
                self.enter("ryuuenbu",s)
            elif move == 616 and a["combo"] > self.hits:
                self.medium_hits = a["combo"]
                if not s.get("burnout") and not self.extra_cancel and s["p2"]["y"]<=.15 and gap(s)<=1.23:
                    if ((self.planned_ender is None or self.double_rush) and combo_funded(s,3)
                            or self.drill and self.double_rush and a["drive"]>0):
                        self.extra_cancel = True
                        self.finishes = False
                        self.hits = a["combo"]
                        self.medium_base = self.medium_hits = self.cancel_released = None
                        self.enter("cancel",s)
                        return ("parry",)
                    if self.planned_ender is None and combo_funded(s,2) and a["sa"]>=2:
                        self.enter("od",s)
                        return (back,"assist","special")
                # With less than two bars left, the 214H after assisted M once
                # resolved as OD. Cash out the confirmed grounded hit directly.
                if (self.planned_ender=="sa2" and 0<a["drive"]<=2 and a["sa"]>=2
                        and gap(s)<=.98 and s["p2"]["y"]<=.12):
                    self.enter("medium_sa2",s)
                    return (back,"heavy","special")
                if (self.planned_ender=="sa1" and a["sa"]>=1 and gap(s)<=.98 or
                        self.planned_ender is None and 1<=a["sa"]<2 and abs(s["p2"]["x"])<WALL_NEAR and gap(s)<=.98 and not a.get("flames")):
                    self.enter("medium_sa1",s)
                    return ("heavy","special")
                # Send every direction in order even if render frames are skipped.
                motion = (("down",),("down",back),(back,"heavy"))
                if self.motion_frame != frame:
                    self.motion_step += 1
                    self.motion_frame = frame
                return motion[min(2,self.motion_step-1)] if frame-self.entered<32 else None
            elif frame-self.entered <= 32:
                return ()
            else:
                return None
        if self.stage=="medium_sa1":
            return ("heavy","special") if move==616 and age<12 and age%5<3 else ()
        if self.stage=="medium_sa2":
            return (back,"heavy","special") if move==616 and age<12 and age%5<3 else (back,)
        if self.stage=="od":
            if move in (1028,1034):
                self.enter("ryuuenbu",s)
            elif age<14 and combo_funded(s,2):
                return (back,"assist","special") if age%5<3 else (back,)
            else:
                return None
        if self.stage=="stock_medium":
            if move==1032:
                self.enter("ryuuenbu",s)
            elif age<14:
                if self.motion_frame!=frame:
                    self.motion_step+=1
                    self.motion_frame=frame
                return (("down",),("down",back),(back,"medium"))[(self.motion_step-1)%3]
            else:
                return None
        if self.stage == "ryuuenbu":
            ryu_moves = (1027,1033,1028,1034,1032)
            if move in ryu_moves:
                self.ryu_move = move
            mf = a.get("move_frame",0)
            if (move in (1028,1034) and a["sa"]>=2 and a["combo"]>self.medium_hits
                    and 34<=mf<=48):
                direction = back if a["sa"]>=3 else forward(s)
                if self.super_direction!=direction:
                    self.super_direction=direction
                    self.super_motion=0
                    self.super_motion_frame=None
                if mf<41:
                    # Prepare 214214H (SA3/CA) or 236236M (SA2) before the
                    # OD cancel window. Hitstop must not advance the motion.
                    if mf!=self.super_motion_frame:
                        self.super_motion=min(5,self.super_motion+1)
                        self.super_motion_frame=mf
                    return (("down",),("down",direction),(direction,),("down",),
                            ("down",direction))[self.super_motion-1]
                if self.super_frame is None:
                    self.super_frame=frame
                if self.super_motion==5 and frame==self.super_frame and mf<=45:
                    return (direction,"heavy" if a["sa"]>=3 else "medium")
                prefix = ("down",) if a["sa"]>=3 else (back,)
                if self.super_motion==5 and frame-self.super_frame==1:
                    return prefix
                return (*prefix,"heavy","special") if (frame-self.super_frame)%5<3 else prefix
            if move in (1012,1018):
                self.enter("finish",s)
            elif move==1032 and self.juggle=="medium_flame":
                self.medium_hits = self.finisher_base
                self.finisher_base = self.juggle = None
                self.juggle_frames = 0
                self.enter("ryuuenbu",s)
            elif frame-self.entered > 85:
                return None
            elif (self.medium_hits is None or a["combo"] <= self.medium_hits
                  or move in ryu_moves and remaining(a)>5):
                return ()
            elif move in ryu_moves or move < 100:
                b = s["p2"]
                if (330<=b["move"]<=344 or move<100 and not b.get("hitstun",0) and b["y"]<=.12):
                    self.enter("done",s)
                    return ()
                if self.finisher_base is None:
                    self.finisher_frame = frame
                    self.finisher_base = a["combo"]
                    stock = a.get("flames") or 0
                    corner = abs(s["p2"]["x"])>=WALL_NEAR and gap(s)<=1.4
                    if self.planned_ender in ("sa1","sa2") and self.ryu_move in (1027,1033):
                        if self.planned_ender=="sa2" and a["sa"]>=2 or self.planned_ender=="sa1" and corner and a["sa"]>=1:
                            self.juggle=self.planned_ender
                    elif self.planned_ender is not None:
                        self.juggle=None  # Confirm the light Shinobibachi before SA3/CA.
                    elif 2<=a["sa"]<3 and self.ryu_move in (1027,1033):
                        self.juggle = "sa2"
                    elif (1<=a["sa"]<3 and (corner
                          or self.ryu_move in (1032,1033) and stock>0 and gap(s)<=1.4)):
                        self.juggle = "sa1"
                    elif self.ryu_move==1033 and stock>0 and a["sa"]<3:
                        self.juggle = "medium_flame"
                    elif self.ryu_move in (1032,1028,1034):
                        # The medium flame knockdown stranded all twelve recorded DP
                        # attempts. OD's mid-screen follow-up also needs a valid cancel.
                        self.enter("done",s)
                        return ()
                if self.juggle in ("sa1","sa2"):
                    prefix = (back,) if self.juggle=="sa2" else ()
                    return (*prefix,"heavy","special") if (frame-self.finisher_frame)%5<3 else prefix
                if self.juggle=="medium_flame":
                    motion = (("down",),("down",back),(back,"medium"))
                    if self.juggle_sample!=frame:
                        self.juggle_sample = frame
                        self.juggle_frames += 1
                    return motion[(self.juggle_frames-1)%3]
                return ("down",back,"special") if (frame-self.finisher_frame)%5<3 else ("down",back)
        if (self.stage == "finish" and self.planned_ender in (None,"sa3","ca") and move in (1012,1018) and a["sa"]>=3
                and self.finisher_base is not None and a["combo"]>self.finisher_base):
            if self.planned_ender in ("sa3","ca"):
                mf=a.get("move_frame",0)
                if mf<19:
                    if self.super_motion_frame!=mf:
                        self.super_motion_frame=mf
                        self.super_motion=min(5,self.super_motion+1)
                    return (("down",),("down",back),(back,),("down",),("down",back))[self.super_motion-1]
                if self.super_motion==5 and self.super_frame is None:
                    self.super_frame=frame
                    return (back,"heavy")
            if self.super_frame is None:
                self.super_frame = frame
            return ("down","heavy","special") if (frame-self.super_frame)%5<3 else ("down",)
        return ()


def recipe_context(move,distance,target_x,flames,drive,sa,hp,phase):
    return json.dumps((move,distance>.98,abs(target_x)>=WALL_NEAR,min(2,int(flames or 0)),
                       int(drive)>=5,int(sa),sa%1>=.7,sa>=2.7 and hp<=.25,phase=="punish"))


def distinguish_scaled_kick(context,opener_damage):
    # Older records used the same range/resource key for full and half-damage 2MK.
    if opener_damage==300 and context.startswith("[623,"):
        fields=json.loads(context)
        fields[0]=[623,300]
        return json.dumps(fields)
    return context


class ShinobibachiJuggle:
    """Confirmed OD Shinobibachi launch, jump M, then an air special or landing super."""
    rushed=False

    def __init__(self,s,ender):
        self.stage="launch"
        self.ender=ender
        self.entered=s["frame"]
        self.hits=s["p1"]["combo"]
        self.height=0
        self.airborne=False

    def step(self,s):
        a,b=s["p1"],s["p2"]
        frame=s["frame"]
        age=frame-self.entered
        toward=forward(s)
        back="left" if toward=="right" else "right"
        if self.stage=="launch":
            if a["move"] in (1015,1021) and a["combo"]>self.hits:
                if remaining(a)>4:
                    return ()
                self.stage,self.entered,self.hits="jump",frame,a["combo"]
            elif age<=16 and a["move"] in (605,616,623):
                return ("down","assist","special") if age%5<3 else ("down",)
            else:
                return () if a["move"] in (1015,1021) and age<85 else None
        if self.stage=="jump":
            if a["y"]<=.12:
                return (toward,"up") if not self.airborne and frame-self.entered<10 else None
            self.airborne=True
            if 650<=a["move"]<700 and a["combo"]>self.hits:
                self.hits=a["combo"]
                self.stage,self.entered="air_confirm",frame
            else:
                descending=a["y"]<self.height
                self.height=max(self.height,a["y"])
                late=self.ender in ("sa1","sa3","ca")
                if gap(s)<=1.45 and abs(a["y"]-b["y"])<1.3 and (not late or descending):
                    return ("medium",) if frame%4<2 else ()
                return ()
        if self.stage=="air_confirm":
            age=frame-self.entered
            if self.ender in ("sa1","sa3","ca"):
                if a["y"]>.12:
                    return ()
                meter=1 if self.ender=="sa1" else 3
                if a["sa"]<meter or gap(s)>(1.1 if meter==1 else 1.5) or not b.get("hitstun",0):
                    return None
                prefix=() if meter==1 else ("down",)
                return (*prefix,"heavy","special") if age%4<2 else prefix
            od=self.ender=="sa2"
            if a["y"]>.12 and a["move"]>=900 and a["combo"]>self.hits:
                if od and a["sa"]>=2:
                    return ("heavy","special") if age%4<2 else ()
                return ()
            if 650<=a["move"]<700 and a["y"]>.12 and age<18:
                if od and not combo_funded(s,2):
                    return None
                return (("assist","special") if od else ("special",)) if age%4<2 else ()
        return None


class AssistRoute:
    """One starter, then continue only while Mai's own combo is still live."""
    def __init__(self, action, start, phase="react", prefer_drive=True, rush_damage=None, recipe_picker=None):
        self.action = action
        self.attack = {"install":"medium","interrupt_jab":"light"}.get(action,action)
        self.start = start
        self.phase = phase
        self.poke_move = None
        self.pressed = None
        self.confirm_combo = start["p1"]["combo"]
        self.confirm_lost = start["p2"]["lost"]
        self.press_blocks = start["p2"]["blocks"]
        self.confirmed = None
        self.peak = 0
        self.hit_damage = 0
        self.last_press = None
        self.install_sent = False
        self.sa3_press = None
        self.sa3_move = None
        self.outcome = "no_confirm"
        self.prefer_drive = prefer_drive
        self.rush_damage = rush_damage
        self.recipe_picker = recipe_picker
        self.recipe = self.recipe_context = None
        self.opener_damage = 0
        self.ryu_motion_frame = None
        self.ryu_motion_step = 0
        self.pressure_block_frame = None
        self.link_hits = None
        self.link_press_frame = None
        self.standing_link = False
        self.extension = None
        self.branch = {"rush":"raw_rush","rush_low":"raw_rush_low","rush_throw":"raw_rush_throw",
                       "rush_overhead":"raw_rush_overhead"}.get(action,"short")
        self.comparable = False
        self.drive_decided = False
        self.rush_started = False
        self.super_choice = None
        self.super_start = None
        self.rush_check_frame = None
        self.dash_step = 0
        self.dash_frame = None
        self.second_forward_frame = None
        self.parry_requested = False

    def drive_link_in_range(self,s):
        # A tip 2MK against Blanka left 20 frames of hitstun at 1.214;
        # the rush attack was blocked. Keep closer hits and longer reactions.
        a,b=s["p1"],s["p2"]
        return not (b["id"]==BLANKA_ID and a["move"]==623 and b["move"]==209
                    and gap(s)>=1.2 and b.get("hitstun",0)<=20 and self.phase!="combo_drill")

    def choose_recipe(self,s):
        """Choose at the first confirmed ground hit, with both players' current resources."""
        a,b=s["p1"],s["p2"]
        move=a["move"]
        if self.recipe is not None or self.recipe_picker is None or b["y"]>.12:
            return
        if move not in (605,613,614,615,616,623) or self.action not in GROUND_STARTERS|{"rush","rush_overhead"}:
            return
        distance=gap(s)
        if distance>1.55:
            return
        cancellable=move in (605,616,623)
        self.opener_damage=b["lost"]-self.start["p2"]["lost"]
        scaled_kick=move==623 and self.opener_damage==300
        candidates=[]
        if cancellable and combo_funded(s,3) and self.drive_link_in_range(s):
            candidates.append("drive")
            if abs(b["x"])>=WALL_NEAR:
                candidates.append("drive_tc")
            finishers=["no_sa"]
            # A long conversion can build the missing fraction; only issue the
            # super if the gauge is actually full when its cancel window opens.
            # The scaled 4HK and assisted medium built .128 before the
            # midscreen SA1 cancel. Later special hits cannot fund that cancel.
            corner=abs(b["x"])>=WALL_NEAR
            # A recorded route from x=-5.35 reached the wall and could spend
            # the meter built by Ryuuenbu on a later SA1 juggle.
            carries_to_wall=(abs(b["x"])>=WALL_NEAR-1.1 and (b["x"]-a["x"])*b["x"]>0)
            sa1_ready=a["sa"]+.128>=1 if scaled_kick and not (corner or carries_to_wall) else a["sa"]>=.7
            if sa1_ready and (distance<=.98 or corner):
                finishers.append("sa1")
            if a["sa"]>=1.7:
                finishers.append("sa2")
            if a["sa"]>=2.7:
                finishers.append("ca" if a["hp"]<=.25 else "sa3")
            # Only the dedicated drill rehearses a second cancel into burnout.
            for ender in finishers:
                candidates.append("drc_"+ender)
                if self.phase=="combo_drill" and s["mode"]==2 and a["drive"]>=5:
                    candidates.append("double_drc_"+ender)
        if cancellable and combo_funded(s,2) and (a["sa"]>=2 or abs(b["x"])>=WALL_NEAR):
            candidates.append("od_juggle")
        if cancellable and combo_funded(s,2):
            candidates.append("od_bee_no_sa")
            if a["sa"]>=1 and (a.get("flames") or abs(b["x"])>=WALL_NEAR):
                candidates.append("od_bee_sa1")
            if a["sa"]>=2 and combo_funded(s,4):
                candidates.append("od_bee_sa2")
            if a["sa"]>=3:
                candidates.append("od_bee_ca" if a["hp"]<=.25 else "od_bee_sa3")
        if cancellable and a.get("flames") and distance<=1.45:
            candidates.append("stock_medium")
        target=self.start["p2"]
        normal=NORMALS.get((target["id"],target["move"]))
        standing_punish=(normal and normal.command.startswith("5") or
                         target["id"]==ZANGIEF_ID and target["move"] in SPD_START)
        if move==605 and self.phase=="punish" and standing_punish and distance<=1.15:
            candidates.append("heavy_ryu")
        if (move==605 and self.phase=="punish" and distance<=.85 and b.get("hitstun",0)>=22
                and combo_funded(s,2)):
            candidates.append("fan_pc_no_sa")
            if a["sa"]>=1 and abs(b["x"])>=WALL_NEAR:
                candidates.append("fan_pc_sa1")
            if a["sa"]>=2:
                candidates.append("fan_pc_sa2")
            if a["sa"]>=3:
                candidates.append("fan_pc_ca" if a["hp"]<=.25 else "fan_pc_sa3")
        if a["sa"]>=3:
            candidates.append("shinobi_sa3")
        if a["sa"]>=2:
            candidates.append("sa2")
        if a["sa"]>=1 and distance<=.98:
            candidates.append("sa1")
        if move==616 and distance<=.82:
            # The contact gap can be .65 while the gap before the light input
            # exceeds 1.15. These ground hit reactions have recorded pushback.
            if self.phase=="combo_drill" or b["move"] not in (205,213):
                candidates.append("medium_light_bee")
        if cancellable:
            manual=(move==605 and self.phase in ("punish","parry_punish") and a.get("stop",0)>=5)
            candidates.append("manual_light_ryu" if manual else "light_ryu")
        candidates.append("light_bee")
        self.recipe_context=recipe_context(move,distance,b["x"],a.get("flames"),a["drive"],a["sa"],
                                           a["hp"],self.phase)
        self.recipe_context=distinguish_scaled_kick(self.recipe_context,self.opener_damage)
        self.recipe=self.recipe_picker(s,self.recipe_context,candidates)
        self.branch=self.recipe
        self.drive_decided=True
        if self.recipe.startswith(("drc_","double_drc_")):
            self.extension=DriveExtension(s,self.phase,starter_gap=gap(self.start))
            self.extension.double_rush=self.recipe.startswith("double_drc_")
            self.extension.planned_ender=self.recipe.split("drc_",1)[1]
        elif self.recipe.startswith("fan_pc_"):
            self.extension=DriveExtension(s,self.phase)
            self.extension.enter("charged_fan",s)
            self.extension.fan_flame=bool(a.get("flames"))
            self.extension.planned_ender=self.recipe.removeprefix("fan_pc_")
        elif self.recipe.startswith("od_bee_"):
            self.extension=ShinobibachiJuggle(s,self.recipe.removeprefix("od_bee_"))
        elif self.recipe in ("drive","drive_tc","od_juggle","stock_medium","heavy_ryu"):
            self.extension=DriveExtension(s,self.phase,starter_gap=gap(self.start))
            self.extension.prefer_target_combo=self.recipe=="drive_tc"
            if self.recipe not in ("drive","drive_tc"):
                self.extension.enter("od" if self.recipe=="od_juggle" else self.recipe,s)
                self.extension.medium_hits=a["combo"]
        elif self.recipe in ("sa1","sa2"):
            self.super_choice,self.super_start=self.recipe,move
        elif self.recipe=="medium_light_bee":
            self.link_hits=a["combo"]

    def classify(self,events):
        if self.outcome!="no_confirm":
            return self.outcome
        moves = {e[1] for e in events}
        if self.action in RUSH_OPENERS and 760 not in moves:
            return "rush_no_dash"
        if self.action in RUSH_OPENERS and self.pressed is None:
            return "rush_no_attack"
        if self.action=="rush_throw":
            return throw_result(events,self.pressed is not None,self.start["p2"]["id"])
        if any(e[2] in (715,717,720,724) for e in events):
            return "opponent_throw"
        if any(33<=e[2]<=42 or 650<=e[2]<=657 for e in events):
            return "opponent_jump"
        starters = {"rush":(643,),"rush_low":(623,),"rush_overhead":(651,),"intercept":(623,),"quick_punish":(613,614,615)}
        expected = starters.get(self.action) or (ASSIST_START[self.action],)
        return "starter_no_contact" if moves.intersection(expected) else "no_starter"

    def starter_contact(self,s):
        a,b = s["p1"],s["p2"]
        # DI armor can increase the attacker's combo count and the defender's
        # lost life while the defender continues their impact animation.
        if self.action=="rush_throw" or b["move"]==857 or b["move"]==impact_start_motion(b["id"]) and b.get("move_frame",0)<26:
            return False
        starter = (a["move"] in (613,614,615) if self.action=="quick_punish" else
                   a["move"]==643 if self.action=="rush" else
                   a["move"]==651 if self.action=="rush_overhead" else
                   a["move"]==623 if self.action in ("intercept","rush_low") else a["move"]==ASSIST_START[self.action])
        if self.phase=="fan_hit" and (not starter or a.get("move_frame",0)<5):
            self.confirm_combo,self.confirm_lost = a["combo"],b["lost"]
            return False
        return starter and a["combo"]>self.confirm_combo and b["lost"]>self.confirm_lost

    def awaiting_rush_input(self,s):
        # A threat can interrupt the policy between the second tap and the
        # game's dash motion. Guard through that short input-latency window.
        return (self.second_forward_frame is not None and not self.rush_started
                and s["p1"]["move"] in (480,481,489)
                and 0<=s["frame"]-self.second_forward_frame<=INPUT_DELAY+1)

    def awaiting_block_punish(self,s):
        a,b=s["p1"],s["p2"]
        if (self.action!="intercept" or self.outcome!="blocked" or a["move"]!=623
                or remaining(a)<=0 or b.get("blocked_move")!=623 or b.get("hitstun",0)):
            return False
        if (b["id"],b["move"])==(JAMIE_ID,603):
            # The exchange ended at 2MK frame 25 of 28. Jamie's jab hit on
            # the next tick, motion frame 4. Release on contact or recovery.
            return 0<=b.get("move_frame",-1)<=4
        if b["id"]==ZANGIEF_ID and b["move"] in SPD_START and gap(s)<=SPD_BUFFER:
            return 0<=b.get("move_frame",-1)<=4
        return (b["id"],b["move"])==(MANON_ID,623) and 0<=b.get("move_frame",-1)<=3

    def raw_rush_opener(self,s):
        a,b = s["p1"],s["p2"]
        age = s["frame"]-self.start["frame"]
        toward = forward(s)
        back = "left" if toward=="right" else "right"
        if (age>55 or toward!=forward(self.start) or defending(s) or jump_threat(s) or 32<=b["move"]<=42
                or ground_threat(s,self.phase) or throw_response(s) or s.get("rush_path")):
            return None
        if (self.action=="rush_low" and self.start["p2"]["move"]==13 and gap(self.start)>POKE_RANGE
                and b["move"]!=13 and manon_free_to_act(s)):
            # A retreat at 1.49 ended in crouch before the first forward tap.
            return None
        if (self.action=="rush_low" and b["id"]==MARISA_ID and self.start["p2"]["move"]==13
                and gap(self.start)>=1.8 and b["move"]==5 and a["move"]!=760
                and self.second_forward_frame is None and not s.get("fan_in_flight")
                and not b.get("hitstun",0) and not b.get("blockstun",0)):
            return None
        if a["move"]==760:
            self.rush_started = True
            if manon_free_to_act(s) and not raw_rush_allowed(
                    s,self.action,start_gap=gap(self.start),parry_requested=True,start_move=self.start["p1"]["move"]):
                return None
            if b["id"]==BLANKA_ID and not raw_rush_allowed(s,self.action):
                return None
            if (b["id"] in (GUILE_ID,CAMMY_ID,MARISA_ID) and self.action=="rush_overhead"
                    and not raw_rush_allowed(s,self.action,parry_requested=True,start_move=self.start["p1"]["move"])):
                return None
            rising = 330<=b["move"]<=342 and remaining(b)>10
            if self.action=="rush_throw":
                if b["id"] in (JP_ID,MARISA_ID) and not raw_rush_allowed(s,self.action):
                    return None
                if throw_open(s,from_rush=True):
                    self.pressed = self.last_press = s["frame"]
                    return ("throw",)
                return (toward,)
            reach = 1.28 if self.action=="rush_low" else 1.04
            if a.get("move_frame",0)>=6 and gap(s)<=reach and b["y"]<=0.12 and not rising:
                if (b["id"]==GUILE_ID and self.action=="rush_low" and b["move"]==4
                        and b.get("input_bits")==((8 if toward=="right" else 4)|2)
                        and b.get("move_frame",0)>=NORMALS[MAI_ID,623].startup
                        and not s.get("fan_in_flight") and not b.get("hitstun",0) and not b.get("blockstun",0)):
                    # Guile was already crouch-blocking before Mai reached 2MK range.
                    return None
                self.pressed = self.last_press = s["frame"]
                self.press_blocks = b["blocks"]
                self.confirm_combo,self.confirm_lost = a["combo"],b["lost"]
                if self.action=="rush_overhead":
                    return (toward,"medium")
                return ("down","medium") if self.action=="rush_low" else (back,"heavy")
            return (toward,)
        if (b["id"]==CAMMY_ID and self.action=="rush_low" and self.parry_requested
                and self.second_forward_frame is None and self.start["p2"]["move"]==13 and b["move"]==9
                and not s.get("fan_in_flight") and not b.get("hitstun",0) and not b.get("blockstun",0)):
            # Cammy reversed her retreat before the second tap and checked the dash with 5MK.
            return None
        # Once parry is in progress a change of walking direction alone is
        # no reason to abandon the dash. Still abort for strikes and throws.
        continuing_low=(b["id"]==GUILE_ID and self.action=="rush_low" and self.parry_requested
                        and (a["move"] in (480,481,489) or age<=INPUT_DELAY and 0<a["move"]<20)
                        and 0<b["move"]<17
                        and not ((b.get("input_bits") or 0)&~14) and not s.get("pending_input")
                        and not s.get("guile_boom_guard"))
        if self.rush_started or age>32 or not (continuing_low or raw_rush_allowed(
                s,self.action,start_gap=gap(self.start),parry_requested=self.parry_requested,
                start_move=self.start["p1"]["move"] if self.parry_requested else None,setup_elapsed=age)):
            return None
        if (not can_spend(s,1) and a["move"] not in (480,481,489)
                or s.get("burnout") or self.dash_step<2 and a["drive"]<DRIVE_RESERVE+.5):
            return None
        # In the match log the second forward produced parry startup (480)
        # and no dash. Enter parry first and tap forward twice while holding it.
        if self.dash_frame is None:
            self.parry_requested=True
            if a["move"] not in (480,481,489):
                return ("parry",)
            self.dash_frame = s["frame"]
        elif s["frame"]-self.dash_frame>=3:
            self.dash_step = min(3,self.dash_step+1)
            self.dash_frame = s["frame"]
            if self.dash_step==2:
                self.second_forward_frame=s["frame"]
        return ((toward,"parry"),("parry",),(toward,"parry"),(toward,))[self.dash_step]

    def step(self, s):
        a,b = s["p1"],s["p2"]
        frame = s["frame"]
        back = "left" if forward(s) == "right" else "right"
        if self.action in RUSH_OPENERS and self.pressed is None:
            return self.raw_rush_opener(s)
        if self.action=="rush_throw":
            return ("throw",) if frame-self.pressed<3 else None
        if self.pressed is None:
            punish = (self.phase=="punish" or s.get("rush_path")) and punish_action(s,s.get("recent_block",False))==self.action
            in_range = (poke_window(s,self.phase) if self.action == "intercept" else
                        (punish or gap(s) <= 0.84) if self.action == "interrupt_jab" else
                        punish or gap(s) <= CLOSE or (self.action == "medium" and
                        (medium_punish(s) or (self.phase == "punish" or s.get("rush_path")) and gap(s) <= 0.9)))
            continuing_di = self.phase=="punish" and (s.get("di_followup") or s.get("di_wall_followup"))
            continuing_fan = self.phase=="fan_hit" and self.action=="medium" and fan_followup(s,self.phase)=={"medium":1}
            if continuing_fan:
                in_range = True
            if self.action=="medium" and self.phase in ("react","after_block") and open_ground(s):
                in_range = gap(s)<=1.04
            if self.action=="standing_medium":
                in_range=standing_medium_window(s)
            if self.action=="heavy" and self.phase in ("react","after_block") and pressure_heavy_window(s):
                in_range=True
            if self.phase=="combo_drill" and s["mode"]==2 and self.action in ("intercept","medium","heavy"):
                reach=POKE_RANGE if self.action=="intercept" else 1.04
                in_range=gap(s)<=reach and 0<b["move"]<20
            if self.phase in ("startup_check","input_check"):
                in_range = startup_check(s)==self.action
            elif self.phase.startswith("rush_") and rush_check(s)==self.action:
                in_range = True
            elif self.phase=="take_turn":
                in_range = self.action==take_turn(s)
            elif self.phase=="approach_check":
                in_range = self.action==check_approach(s)
            elif self.phase=="parry_punish":
                in_range = self.action==parry_punish(s)
            if (not in_range or defending(s) and not (punish and buffered_block(s))
                    or (a["combo"] and not (continuing_di or continuing_fan)) or b["y"] > 0.15):
                return None
            self.pressed = self.last_press = frame
            if self.phase in ("rush_raw","rush_cancel"):
                self.rush_check_frame=b.get("move_frame")
        if b["blocks"] > self.press_blocks:
            if (self.confirmed is None and drive_pressure(s) and a["move"] in (605,616,623)
                    and b.get("blocked_move")==a["move"] and b.get("blockstun",0)>0
                    and not defending(s) and b["y"]<=.12 and gap(s)<=1.23
                    and forward(s)==forward(self.start)):
                if self.pressure_block_frame is None and a.get("stop",0)>0:
                    self.pressure_block_frame=frame
                if self.pressure_block_frame is not None and frame-self.pressure_block_frame<10:
                    self.outcome="blocked"
                    return (back,"special")
            self.outcome = "blocked" if self.confirmed is None else "followup_blocked"
            return None
        if defending(s) and not (self.phase=="punish" and self.confirmed is None and buffered_block(s)):
            self.outcome = "interrupted" if self.confirmed is None else "followup_interrupted"
            return None
        if self.confirmed is None:
            # The action ID and combo counter exclude poison ticks, chip and
            # damage from a projectile while Mai is performing another move.
            if self.starter_contact(s):
                self.confirmed = frame
                self.outcome = "confirmed"
                if self.action in ("intercept","rush_low"):
                    self.poke_move = a["move"]
                if self.action == "rush":
                    self.extension = DriveExtension(s,self.phase)
                    self.extension.enter("back_heavy",s)
                    self.extension.hits = self.confirm_combo
                    self.extension.rushed = True
            elif frame - self.pressed >= 26 or forward(s) != forward(self.start):
                return None
            elif (frame-self.pressed<3 or self.rush_check_frame is not None
                  and b["move"]==self.start["p2"]["move"] and b.get("move_frame",99)-self.rush_check_frame in (0,1,2)
                  or self.phase in ("rush_raw","rush_cancel")
                  and 5<=frame-self.pressed<=8 and rush_check(s)==self.action):
                if self.action=="rush":
                    return (back,"heavy")
                if self.action=="rush_overhead":
                    return (forward(s),"medium")
                if self.action=="quick_punish":
                    return ("down","light")
                if self.action=="standing_medium":
                    return ("medium",)
                return ("down","medium") if self.action in ("intercept","rush_low") else ("assist",self.attack)
            else:
                return (back,"down")
        if a["combo"] < self.peak or a["combo"] == 0 or frame-self.confirmed > 1200:
            if b["life"]==0:
                self.hit_damage = max(self.hit_damage,b["lost"]-self.start["p2"]["lost"])
            return None
        self.peak = max(self.peak,a["combo"])
        self.hit_damage = max(self.hit_damage,b["lost"]-self.start["p2"]["lost"])
        if b["life"]==0:
            return None
        if a["move"] >= 1200:
            return ()
        rush_medium=(self.action=="rush_overhead" and self.extension is None or self.action=="rush"
                     and self.extension is not None and self.extension.stage=="back_heavy")
        if (rush_medium and self.recipe_picker and not self.recipe and a["move"]==616
                and a["combo"]>self.confirm_combo+1 and (self.phase=="combo_drill" or b["life"]>1500)):
            self.confirmed=frame
            self.extension=None
            self.choose_recipe(s)
        if self.action=="standing_medium" and not self.standing_link:
            if a["move"]==623 and a["combo"]>self.confirm_combo+1:
                self.standing_link=True
                self.confirmed=frame
                self.poke_move=623
                self.link_press_frame=None
            elif (a["move"]==610 and remaining(a)<=4 or a["move"]<100):
                # The Modern standing M links into 2M on counter hit. Check
                # the actual hitstun and pushback before pressing the second M.
                delay=remaining(a) if a["move"]==610 else INPUT_DELAY+s.get("read_lag_frames",0)
                if gap(s)<=POKE_RANGE and b.get("hitstun",0)-delay>=7:
                    if self.link_press_frame is None:
                        self.link_press_frame=frame
                    return ("down","medium") if (frame-self.link_press_frame)%4<2 else ("down",)
                return recovery_guard(s)
            else:
                return recovery_guard(s)
        if self.action=="rush_overhead" and self.extension is None and not self.recipe:
            if a["move"]==616 and a["combo"]>self.confirm_combo+1:
                self.extension=DriveExtension(s,self.phase)
                self.extension.enter("medium",s)
                self.extension.hits=self.confirm_combo+1
            elif (a["move"]==651 and remaining(a)<=5 or a["move"]<100) and gap(s)<=1.15 and b.get("hitstun",0)>=5:
                return ("assist","medium") if frame%4<2 else ("assist",)
            else:
                return ()
        # Choose once, on contact. At tip range SA1 can miss after pushback.
        if frame==self.confirmed and a["move"] in (605,613,614,615,616,623):
            life,sa = b["life"],a["sa"]
            direct_finish=(life<=1500 and sa>=3 and gap(s)<=1.55
                           or life<=1250 and sa>=2 and gap(s)<=1.65
                           or life<=1100 and sa>=1 and gap(s)<=.98)
            if self.phase=="combo_drill" or not direct_finish:
                self.choose_recipe(s)
        if frame==self.confirmed and not self.recipe and a["move"] in (605,613,614,615,616,623):
            life,sa = b["life"],a["sa"]
            if life<=1500 and sa>=3 and gap(s)<=1.55:
                self.super_choice = "sa3"
            elif life<=1250 and sa>=2 and gap(s)<=1.65:
                self.super_choice = "sa2"
            elif life<=1100 and gap(s)<=0.98 and sa>=1:
                self.super_choice = "sa1"
            elif (2<=sa<3 and gap(s)<=1.65
                  and (not combo_funded(s,2) or self.action=="quick_punish")):
                self.super_choice = "sa2"
            elif (1<=sa<2 and (not combo_funded(s,3) or not self.prefer_drive or self.action=="quick_punish")
                  and gap(s)<=0.98 and a.get("flames")==0
                  and (self.action in ("medium","install","heavy","quick_punish") or a["drive"]<4)):
                self.super_choice = "sa1"
            if self.super_choice:
                self.super_start = a["move"]
                self.branch = self.super_choice
        if self.super_choice and a["move"]==self.super_start and frame-self.confirmed<12:
            prefix = {"sa1":(),"sa2":(back,),"sa3":("down",)}[self.super_choice]
            return (*prefix,"heavy","special") if (frame-self.confirmed)%5<3 else prefix
        if self.recipe in ("sa1","sa2"):
            return recovery_guard(s)
        od_super = a["sa"]>=3 and gap(s)<=1.45
        od_ender = (combo_funded(s,2) and a["move"] in (605,616,623)
                    and (od_super or gap(s)<=1.55 and 1<=a["sa"]<3
                         and (a["sa"]>=2 or abs(b["x"])>=WALL_NEAR)
                         and (a.get("flames") or a.get("flames")==0 and gap(s)<=.98)))
        if (not self.drive_decided and not self.super_choice
                and self.action in GROUND_STARTERS and self.extension is None
                and b["y"] <= 0.15 and a["move"] in (601,605,616,623)
                and (frame==self.confirmed or a["move"]==601 and a["combo"]>self.confirm_combo+1)
                and not (a["sa"]>=3 and b["life"]<=1500)):
            self.drive_decided = True
            key=(b["id"],a["move"],a["combo"],self.hit_damage)
            samples=self.rush_damage.get(key,()) if self.rush_damage else ()
            finishes=len(samples)>=2 and 0<b["life"]<=min(samples)
            funded=combo_funded(s,3,finishes) and self.drive_link_in_range(s)
            self.comparable = funded and not finishes
            prefer_drive=self.prefer_drive
            if prefer_drive is None:
                prefer_drive=not od_ender
            if funded and (prefer_drive or finishes):
                self.branch = "drive"
                self.extension = DriveExtension(s,self.phase,finishes,starter_gap=gap(self.start))
        if (frame==self.confirmed and self.extension is None and not self.super_choice
                and od_ender and not self.recipe):
            self.branch = "od_juggle"
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("od",s)
            self.extension.medium_hits = a["combo"]
        if (frame==self.confirmed and self.extension is None and not self.super_choice
                and a.get("flames") and a["move"] in (605,616,623) and a["sa"]<3
                and gap(s)<=1.45 and not self.recipe):
            self.branch = "stock_medium"
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("stock_medium",s)
            self.extension.medium_hits = a["combo"]
        if (frame==self.confirmed and self.extension is None and not self.super_choice and a["move"]==605
                and self.start["p2"]["id"]==ZANGIEF_ID and self.start["p2"]["move"] in SPD_START
                and gap(s)<=1.15 and b["y"]<=.12 and not can_spend(s,2) and not self.recipe):
            self.branch = "heavy_ryu"
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("heavy_ryu",s)
            self.extension.medium_hits = a["combo"]
        if self.extension is not None:
            controls = self.extension.step(s)
            self.rush_started |= self.extension.rushed
            if self.extension.stage=="target_combo":
                self.branch = "raw_rush_tc" if self.action=="rush" else "drive_tc"
            if controls is not None:
                return controls
            if self.extension.rushed or self.recipe:
                return recovery_guard(s)
            self.extension = None
        if self.recipe=="manual_light_ryu":
            if a["move"]!=605 or frame-self.confirmed>=14 or forward(s)!=forward(self.start):
                return recovery_guard(s)
            if self.ryu_motion_frame!=frame:
                self.ryu_motion_frame=frame
                self.ryu_motion_step+=1
            if self.ryu_motion_step<=3:
                return (("down",),("down",back),(back,"light"))[self.ryu_motion_step-1]
            # If the motion was missed, use the shortcut before the cancel closes.
            return (back,"special") if not a.get("stop",0) and frame-self.confirmed>=7 else (back,)
        if self.recipe in ("light_bee","light_ryu","medium_light_bee","shinobi_sa3"):
            # A-M > 2L is a close-range link. Wait for a second actual hit before
            # cancelling the light, even if the opener's combo counter is still visible.
            if self.recipe=="medium_light_bee" and a["combo"]<=self.link_hits:
                if (a["move"]==616 and remaining(a)<=4 or a["move"]<100) and b.get("hitstun",0)>=4 and gap(s)<=.94:
                    if self.link_press_frame is None:
                        self.link_press_frame=frame
                    return ("down","light") if (frame-self.link_press_frame)%4<2 else ("down",)
                return ()
            if (a["move"] in (605,613,614,615,616,623) and
                    (self.recipe=="medium_light_bee" or frame-self.confirmed<14)):
                if self.recipe=="light_ryu":
                    return (back,"special") if (frame-self.confirmed)%5<3 else (back,)
                return ("down",back,"special") if (frame-self.confirmed)%5<3 else ("down",back)
            if (self.recipe=="shinobi_sa3" and a["move"] in (1012,1018) and a["combo"]>self.confirm_combo+1
                    and a.get("move_frame",0)>=19 and a["sa"]>=3):
                return ("down","heavy","special") if frame%5<3 else ("down",)
            return recovery_guard(s)
        if self.action in ("medium","install") and a["move"] in (1028,1034):
            # The assist can return to its first normal while the previous combo
            # count is still displayed. Only issue a known special follow-up.
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("ryuuenbu",s)
            self.extension.medium_hits = self.start["p1"]["combo"]+1
            return self.extension.step(s)
        # Buffer the super on a confirmed cancelable normal or special. Release
        # between pulses, then resume the assist if this cancel window closes.
        if (a["sa"]>=3 and self.action in GROUND_STARTERS and not self.super_choice
                and a["move"] in (601,605,613,614,615,616,623) and frame-self.confirmed<14):
            self.branch = "shinobi_sa3"
            return ("down",back,"special") if (frame-self.confirmed)%5<3 else ("down",back)
        if (a["sa"]>=3 and a["move"] in SA3_CANCEL and a["move"]>=1000
                and a["combo"]>self.start["p1"]["combo"]+1):
            if a["move"] in (1012,1018) and a.get("move_frame",0)<19:
                return ()
            if self.sa3_move != a["move"]:
                self.sa3_press, self.sa3_move = frame, a["move"]
            elapsed = frame - self.sa3_press
            if elapsed < 12:
                return ("down","heavy","special") if elapsed % 6 < 3 else ("down",)
        if self.action=="quick_punish":
            elapsed = frame-self.confirmed
            if a["move"] in (613,614,615) and elapsed<14:
                return ("down",back,"special") if elapsed%6<3 else ("down",back)
            return recovery_guard(s)
        if self.action in ("intercept","rush_low","standing_medium"):
            elapsed = frame-self.confirmed
            if self.branch=="short" and elapsed==0 and (a["drive"]<4 or s.get("burnout")):
                if 2<=a["sa"]<3:
                    self.branch = "sa2"
            if a["move"]==623 and elapsed<10 and self.branch=="sa2":
                return (back,"heavy","special") if elapsed%6<3 else (back,)
            if a["move"] == self.poke_move and frame - self.confirmed < 14:
                return (back,"special") if (frame-self.confirmed) % 6 < 3 else (back,)
            return recovery_guard(s)
        if self.action == "install" and not self.install_sent and a["sa"] >= 1:
            self.install_sent = True
            self.last_press = frame
        if self.install_sent and frame-self.last_press < 4:
            return ("heavy","special")
        if self.install_sent:
            self.install_sent = False
            self.action = "medium"
        if a["move"]<600:
            return ()
        # A repeated Modern assisted medium/heavy can choose an OD follow-up.
        if self.attack in ("medium","heavy") and not (can_spend(s,2) and combo_funded(s,2)):
            if a["move"] in (605,616) and frame-self.confirmed<14 and gap(s)<=1.55:
                return (back,"special") if (frame-self.confirmed)%5<3 else (back,)
            return recovery_guard(s)
        if frame - self.last_press >= 6:
            self.last_press = frame
        return ("assist",self.attack) if frame-self.last_press < 3 else ("assist",)


def fighter_label(fighter):
    return {RYU_ID:"Ryu", LUKE_ID:"Luke", CAMMY_ID:"Cammy", JAMIE_ID:"Jamie", BLANKA_ID:"Blanka", MARISA_ID:"Marisa", MANON_ID:"Manon", GUILE_ID:"Guile", DEE_JAY_ID:"Dee Jay", AKUMA_ID:"豪鬼", CHUN_LI_ID:"春麗", INGRID_ID:"Ingrid", HONDA_ID:"E. Honda", SAGAT_ID:"Sagat", C_VIPER_ID:"C. Viper", DHALSIM_ID:"Dhalsim", ZANGIEF_ID:"Zangief",13: "A.K.I.", JURI_ID: "Juri", MAI_ID: "Mai"}.get(fighter, f"角色 {fighter}")


def gap(s):
    return abs(s["p1"]["x"] - s["p2"]["x"])


def jp_fan_recovery_safe(s,action):
    b=s["p2"]
    if b["id"]!=JP_ID:
        return True
    super_ready=b["sa"]>=3
    if not super_ready and not 120<=b["move"]<190:
        return True
    # Interdiction reaches Mai even at full screen. Only count time JP
    # actually cannot act; a neutral animation's remaining length is not stun.
    unavailable=b.get("blockstun",0)
    if super_ready and 330<=b["move"]<=342:
        unavailable=remaining(b)
    if action is None:
        action="od_fan" if can_spend(s,2) else "fan"
    total={"fan":48,"held_fan":64,"od_fan":42,"double_fan":58}[action]
    counter_startup=18 if super_ready else (20 if b["drive"]>=2 and not s.get("opponent_burnout") else 22)
    return unavailable>=2+INPUT_DELAY+s.get("read_lag_frames",0)+total-counter_startup


def fan_setup(s,action=None):
    a,b = s["p1"],s["p2"]
    passive = 0<b["move"]<17 or 120<=b["move"]<190
    knockdown = 330<=b["move"]<=342 and remaining(b)>=24
    distance = gap(s)
    neutral = (passive and not (a["move"]==b["move"]==1) and b.get("move_frame",0)>=8
               and not s.get("recent_block") and ((b.get("input_bits",0) or 0)&~14)==0)
    return ((neutral or knockdown) and jp_fan_recovery_safe(s,action) and not locked(s) and not defending(s)
            and not s.get("fan_danger") and not s.get("guile_boom_guard") and not s.get("akuma_fire_guard")
            and max(a["y"],b["y"])<=.12 and not a.get("blockstun",0)
            and not s.get("rush_path") and not s.get("pending_input") and not s.get("fan_in_flight")
            and not jp_torbalan_guard(s) and s.get("jp_spike_in",999)>60
            and not s.get("approaching") and distance >= (3.8 if cornered(s) else 2.55 if knockdown
                                                          else 3.8 if b["id"]==JP_ID
                                                          else 3.0 if b["id"]==ZANGIEF_ID else 3.4))


def charge_window(s,action):
    b = s["p2"]
    long_knockdown = 330<=b["move"]<=342 and remaining(b)>=(52 if action=="double_fan" else 36)
    return long_knockdown or (gap(s)>=(4.4 if action=="double_fan" else 4.1)
                              and b.get("move_frame",0)>=12 and not 330<=b["move"]<=342)


def marisa_follow_retreat(s):
    a,b=s["p1"],s["p2"]
    # A fresh retreat reversed after Mai's dash was already committed at 1.76.
    # The successful approach at 1.73 followed fourteen frames of walking.
    return (b["id"]==MARISA_ID and a["move"]==9 and b["move"]==13 and 1.50<gap(s)<2
            and 0<=a.get("move_frame",-1)<=INPUT_DELAY and 0<=b.get("move_frame",-1)<=INPUT_DELAY
            and max(a["y"],b["y"])<=.12 and not defending(s) and not a["combo"]
            and not any(s.get(k) for k in ("fan_in_flight","rush_path","pending_input"))
            and not any(b.get(k,0) for k in ("hitstun","blockstun","stop")))


def raw_rush_allowed(s,action=None,*,start_gap=0,parry_requested=False,start_move=None,setup_elapsed=0):
    b = s["p2"]
    if (b["id"]==ZANGIEF_ID and action=="rush_throw" and 330<=b["move"]<=342
            and not s.get("fan_in_flight") and s["p1"]["move"]!=760):
        travel=max(6,math.ceil((gap(s)-THROW_REACH)/.13))
        return remaining(b)>=max(0,14-setup_elapsed)+travel+INPUT_DELAY
    if b["id"]==JAMIE_ID:
        if s.get("fan_in_flight") or max(start_gap,gap(s))<=NORMALS[JAMIE_ID,617].reach:
            return True
        # Recheck cover before both forward taps. In open neutral Jamie checked
        # from 1.77-2.39; the overhead from 1.73 began with 21 knockdown frames.
        reach={None:1.28,"rush_low":1.28,"rush_throw":THROW_REACH}.get(action,1.04)
        travel=max(6,math.ceil((gap(s)-reach)/.13))
        setup=max(0,14-setup_elapsed)
        if 330<=b["move"]<=342:
            return remaining(b)>=setup+travel
        return max(b.get("hitstun",0),b.get("blockstun",0))>=setup+travel
    if b["id"]==MARISA_ID and action in RUSH_OPENERS:
        if not parry_requested and marisa_follow_retreat(s):
            return False
        exposed=(0<b["move"]<20 or 120<=b["move"]<190) and b["y"]<=.12 and not (
            s.get("fan_in_flight") or b.get("hitstun",0) or b.get("blockstun",0))
        if (action in ("rush","rush_low","rush_overhead") and s["p1"]["move"]!=760
                and not s.get("fan_in_flight") and b["y"]<=.12):
            reach,startup = {"rush":(1.04,8),"rush_low":(1.28,7),"rush_overhead":(1.04,20)}[action]
            cover=max(b.get("hitstun",0),b.get("blockstun",0))
            down_back=b.get("input_bits")== (10 if b["x"]>s["p1"]["x"] else 6)
            if ((b["move"]==5 or cover) and down_back and gap(s)>reach
                    and (back_near_wall(s) or max(gap(s),start_gap)>=2)):
                travel=max(6,math.ceil((gap(s)-reach)/.13))
                if cover < max(0,14-setup_elapsed)+travel+startup-1:
                    return False
        if exposed and not parry_requested and b["move"]==13 and gap(s)>=1.8 and s["p1"]["drive"]<3:
            return False
        if action=="rush":
            return not (exposed and max(start_gap,gap(s))>=2 and b["move"] in (5,9))
        if action=="rush_low":
            if exposed and b["move"]==5 and s.get("marisa_crouch_after_retreat") and gap(s)>=1.8:
                return False
            # Re-evaluate before each forward tap. A retreat at 2.11 became
            # a forward walk before the first tap and 2MP after the second.
            return not (exposed and b["move"]==9 and max(start_gap,gap(s))>=2)
        if action=="rush_overhead":
            distance=max(gap(s),start_gap)
            if exposed and distance>=1.8:
                holding_crouch = b["move"]==5 and b.get("move_frame",-1)>=2*INPUT_DELAY
                if b["move"]==9 or holding_crouch:
                    return False
            return not exposed or distance<2
        if 340<=b["move"]<=342 and not s.get("fan_in_flight"):
            # Compare advancing game frames. Both fighters freeze at dash start.
            # In the match the dash began 14 ticks after the initial parry.
            travel=max(0,math.ceil((gap(s)-THROW_REACH)/.13))
            if s["p1"]["move"]==760:
                return remaining(b)>=travel
            setup=max(0,14-setup_elapsed)
            return remaining(b)>=setup+max(6,travel)+INPUT_DELAY
        return not exposed or s["p1"]["move"]==760 and gap(s)<=THROW_REACH
    if b["id"]==MANON_ID:
        if s.get("fan_in_flight"):
            return True
        origin=s["p1"]["move"] if start_move is None else start_move
        if (not parry_requested and s.get("manon_crouched_after_retreat") and gap(s)>POKE_RANGE
                and manon_free_to_act(s)):
            return False  # Re-selecting an opener during the same crouch is still a chase.
        if (origin in (4,5,13) and b["move"]==5 and max(start_gap,gap(s))>=2
                and manon_free_to_act(s)):
            # Three uncovered dashes from crouch or retreat were checked before the attack.
            return False
        if action=="rush_throw" and manon_free_to_act(s):
            return False
        if manon_free_with_life_lead(s) and (max(start_gap,gap(s))>1.80
                or parry_requested and b["move"]==13 and max(start_gap,gap(s))>POKE_RANGE):
            return False
        if 330<=b["move"]<=344:
            # The stationary parry sequence took 14 advancing frames to start
            # the dash. Both fighters freeze after that; movement resumes together.
            startup,reach={"rush":(8,1.04),"rush_overhead":(20,1.04),
                           "rush_throw":(5,THROW_REACH)}.get(action,(7,1.28))
            travel=max(6,math.ceil((gap(s)-reach)/.13))
            return remaining(b)>=max(0,14-setup_elapsed)+travel+INPUT_DELAY+startup-1
        return not (action=="rush_overhead" and 0<b["move"]<20 and b["life"]<=1500
                    and max(start_gap,gap(s))>POKE_RANGE and not b.get("hitstun",0) and not b.get("blockstun",0))
    if b["id"]==BLANKA_ID:
        if (s.get("fan_in_flight") or b.get("hitstun",0) or b.get("blockstun",0)
                or 330<=b["move"]<=342 and remaining(b)>0):
            return True
        # All three caught rush strikes started outside Blanka's 2MP reach.
        # Against a stocked super, avoid buying an uncovered dash from poke range.
        distance=max(start_gap,gap(s))
        limit=POKE_RANGE if b["sa"]>=3 else NORMALS[BLANKA_ID,616].reach
        return distance<=limit
    if b["id"]==CAMMY_ID:
        if s.get("fan_in_flight") or b.get("hitstun",0) or b.get("blockstun",0):
            return True
        if not parry_requested and POKE_RANGE<gap(s)<2:
            # At 1.47-1.95, Cammy's new retreat reversed during the parry input.
            if b["move"]==13 and 0<=b.get("move_frame",-1)<=8:
                return False
            # Two stationary rushes at 1.68 into an established crouch block
            # lost the parry cost before Cammy's normal appeared on tick five.
            back_bit=8 if b["x"]>s["p1"]["x"] else 4
            if (s["p1"]["move"]==b["move"]==5 and b.get("input_bits")== (back_bit|2)
                    and b.get("move_frame",0)>=7):
                return False
        if action=="rush_overhead" and b["move"]==9:
            return False  # Cammy closed to throw range before the overhead became active.
        if max(start_gap,gap(s))>=2 and b["move"]==5:
            # Both uncovered stationary starts were checked. The walk-in low
            # converted; keep its original movement while the parry input registers.
            origin=s["p1"]["move"] if start_move is None else start_move
            return origin==9 and not s.get("pending_input")
        return True
    if b["id"] in (DEE_JAY_ID,LUKE_ID):
        if b["id"]==LUKE_ID and action=="rush_throw" and not parry_requested:
            # Budget the dash and held parry before committing to a throw.
            # The teched throw left two bars before Luke's Sand Blast sequence.
            cost=.5 if s["p1"]["move"] in (480,481,489) else 1
            if s.get("burnout") or s["p1"]["drive"]<cost+RUSH_PARRY_DRAIN+2:
                return False
        if max(start_gap,gap(s))<=POKE_RANGE or s.get("fan_in_flight") or b.get("hitstun",0) or b.get("blockstun",0):
            return True
        if b["id"]==LUKE_ID and b["move"] in (1,5):
            # Allow a funded approach into settled neutral. A fresh crouch,
            # retreat or held back input was already checking the long rush.
            cost=.5 if s["p1"]["move"] in (480,481,489) else 1
            return (b.get("move_frame",0)>=INPUT_DELAY and (b.get("input_bits") or 0) in (0,2)
                    and not s.get("pending_input") and not s.get("approaching")
                    and not s.get("burnout") and (parry_requested or s["p1"]["drive"]>=cost+2+RUSH_PARRY_DRAIN))
        # With 22 frames left on knockdown he could jump or backdash before contact.
        return 330<=b["move"]<=342 and remaining(b)>(0 if parry_requested else 22)
    if b["id"] not in (JURI_ID,CHUN_LI_ID,INGRID_ID,HONDA_ID,SAGAT_ID,C_VIPER_ID,DHALSIM_ID,RYU_ID,JP_ID,GUILE_ID,AKUMA_ID):
        return True
    if b["id"]==INGRID_ID:
        if s.get("ingrid_projectile_guard"):
            return False
        distance=max(start_gap,gap(s))
        if (s.get("fan_in_flight") or b.get("hitstun",0)>0 or b.get("blockstun",0)>0
                or distance<POKE_RANGE):
            return True
        if distance<2:
            # Ingrid checked the throw and overhead with crouching MP, and
            # the low with 4MK. Keep the option while she is knocked down.
            return 330<=b["move"]<=342 and remaining(b)>0
        cost=.5 if s["p1"]["move"] in (480,481,489) else 1
        return (action in (None,"rush_low") and 0<b["move"]<17
                and not s.get("pending_input") and not s.get("approaching")
                and combo_funded(s,3,opener_cost=cost))
    covered = (s.get("fan_in_flight",False) or b.get("hitstun",0)>0 or b.get("blockstun",0)>0
               or 330<=b["move"]<=342 and remaining(b)>0)
    if b["id"]==AKUMA_ID:
        if not parry_requested:
            # Budget the held frames before entering parry. A dash already
            # buffered on the second forward can still start next frame.
            cost=.5 if s["p1"]["move"] in (480,481,489) else 1
            if not can_spend(s,cost+RUSH_PARRY_DRAIN):
                return False
            # In both failed wake-up throws Mai was still outside throw reach
            # when Gouki recovered. The low reached from the same starting gap.
            if (action=="rush_throw" and b["move"]==340 and remaining(b)<=23
                    and gap(s)>POKE_RANGE and not s.get("fan_in_flight")):
                return False
        return not s.get("akuma_fire_guard") and (covered or max(start_gap,gap(s))<=POKE_RANGE
                and b["move"]!=13 and not risky_neutral_poke(s))
    if b["id"]==GUILE_ID:
        if s.get("guile_boom_guard"):
            return False
        if covered:
            return True
        if s.get("pending_input") or (b.get("input_bits") or 0)&~14:
            return False
        if max(start_gap,gap(s))<=POKE_RANGE:
            return action!="rush_overhead"
        # The uncovered low that converted started against a settled crouch.
        # Reserve enough Drive for a two-bar follow-up after starting the rush.
        cost=.5 if s["p1"]["move"] in (480,481,489) else 1
        return (action in (None,"rush_low") and b["move"]==5 and b.get("move_frame",0)>=12
                and not s.get("approaching")
                and combo_funded(s,2,opener_cost=cost))
    if b["id"]==JP_ID:
        if covered or max(start_gap,gap(s))<=POKE_RANGE:
            return True
        # At midrange JP walked back into a check. A successful low needed
        # enough meter for both the dash and its confirmed cancel.
        cost=.5 if s["p1"]["move"] in (480,481,489) else 1
        return (not s.get("jp_just_rose") and action!="rush_throw" and b["move"] not in (13,14)
                and combo_funded(s,3,opener_cost=cost))
    if b["id"] in (RYU_ID,DHALSIM_ID):
        return covered or max(start_gap,gap(s))<=POKE_RANGE
    if b["id"]==C_VIPER_ID:
        if covered:
            return True
        distance=max(start_gap,gap(s))
        if action in ("rush","rush_throw") and b["move"] in (13,14) and distance>POKE_RANGE:
            return False
        # Viper interrupted long throw approaches even from neutral. The
        # shorter throw that connected from 1.79 still fits inside this range.
        return action!="rush_throw" or distance<=NORMALS[C_VIPER_ID,606].reach+.35
    if b["id"]==SAGAT_ID:
        # From beyond 5LK reach even a retreating Sagat checked Mai during
        # the dash. Retain the original spacing when rechecking parry startup.
        return covered or max(start_gap,gap(s))<NORMALS[SAGAT_ID,611].reach
    if b["id"]==HONDA_ID:
        distance=max(start_gap,gap(s))
        if (not covered and action=="rush_low" and s.get("mode") in (3,4)
                and distance>=1.75 and b["move"] in (13,14)):
            return False
        if not covered and distance>=1.9 and b["sa"]>=3:
            return False
        if not covered and distance>POKE_RANGE and s.get("mode") in (3,4):
            cost=.5 if s["p1"]["move"] in (480,481,489) else 1
            if s["p1"]["drive"]<cost+2:
                return False
        if covered or distance<2:
            return True
        # The plain dash-in was checked twice by 603. An uncovered low
        # converted at the same distance, but cost 4,370 against full Super.
        return b["sa"]<3 and action not in ("rush","rush_throw")
    if b["id"]==CHUN_LI_ID:
        if covered:
            return True
        # Once parry has begun, its half-bar has already been paid.
        cost = .5 if s["p1"]["move"] in (480,481,489) else 1
        if max(start_gap,gap(s))>=2:
            # Against a free opponent this is a long approach. Only the low
            # reaches early, and its hit-confirm needs three more bars.
            return (action in (None,"rush_low") and b["move"]==5 and not s.get("pending_input")
                    and not s.get("approaching") and combo_funded(s,3,opener_cost=cost))
        return not back_near_wall(s) or combo_funded(s,cost)
    # Juri repeatedly checked uncovered parry dashes before Mai could attack.
    # Recheck while entering the dash, since fan cover or knockdown can expire.
    if s.get("pending_input") or s.get("saihasho_active"):
        return False
    return covered


def fan_followup(s,phase):
    a,b = s["p1"],s["p2"]
    if (phase not in ("fan_follow","fan_pressure","fan_hit") or defending(s) or locked(s)
            or b["y"]>.15 or 32<=b["move"]<=42 or ground_threat(s,phase)
            or s.get("rush_path") or s.get("pending_input")):
        return None
    distance = gap(s)
    if phase=="fan_hit" and distance<=1.04 and a["combo"] and b.get("hitstun",0)>=8:
        return {"medium":1}
    if phase=="fan_pressure" and throw_open(s):
        throw = "back_throw" if cornered(s) else "throw"
        return {throw:6,"light":4} if distance<=CLOSE else {throw:1}
    if phase=="fan_pressure" and approach_throw(s):
        return {"walk_throw":6,"guard":2}
    if distance<=1.05:
        return None
    choices = {"walk":9,"stand_guard":2}
    if phase!="fan_follow" and distance<=2.4 and can_spend(s,1) and raw_rush_allowed(s):
        choices["rush"] = 12
    return choices


def round_pose_result(s):
    if s["mode"] in (3,4):
        a,b=s["p1"]["move"],s["p2"]["move"]
        if (416<=a<=419 and b==405) or (a,b)==(412,7):
            return "win"
        if (416<=b<=419 and a==405) or (b,a)==(412,7):
            return "loss"
    return None


def zone(s):
    d = gap(s)
    return "close" if d <= CLOSE else "mid" if d < 1.6 else "far"


def forward(s):
    if gap(s)<.001 and s.get("overlap_forward"):
        return s["overlap_forward"]
    return "right" if s["p1"]["x"] < s["p2"]["x"] else "left"


def open_ground(s):
    a,b=s["p1"],s["p2"]
    mobile=0<a["move"]<200 or s.get("burnout") and a["move"] in (511,512,516)
    return (0<b["move"]<17 and b.get("move_frame",0)>=4 and mobile
            and not a["combo"] and max(a["y"],b["y"])<=.12 and not defending(s)
            and not any(a.get(k,0) or b.get(k,0) for k in ("stop","hitstun","blockstun","full_invuln"))
            and not (b.get("input_bits",0) or 0)&~14 and s.get("read_lag_frames",0)<=1
            and not any(s.get(k) for k in ("rush_path","pending_input","fan_in_flight",
                                           "saihasho_active","ingrid_projectile_guard","dhalsim_fire_guard","guile_boom_guard","akuma_fire_guard","after_throw_tech"))
            and not jump_warning(s) and not risky_neutral_poke(s) and not guile_retreat_watch(s))


def standing_medium_window(s):
    return (POKE_RANGE<gap(s)<=1.48 and open_ground(s) and not s.get("approaching")
            and not s.get("poke_risk") and s["p2"]["id"]!=ZANGIEF_ID
            and not s.get("recent_block") and not s.get("predicted_startup"))


def pressure_heavy_window(s):
    b=s["p2"]
    return (drive_pressure(s) and 1.04<gap(s)<=1.43 and open_ground(s)
            and b["move"]==5 and b.get("move_frame",0)>=8 and not s.get("approaching")
            and not s.get("poke_risk") and not s.get("recent_block") and not s.get("predicted_startup")
            and b["id"]!=ZANGIEF_ID)


def pressure_walk_window(s):
    a,b=s["p1"],s["p2"]
    return (drive_pressure(s) and b["move"]==344 and b.get("full_invuln",0)>0
            and remaining(b)>5 and POKE_RANGE<gap(s)<=2.65 and 0<a["move"]<100
            and not a["combo"] and not defending(s) and not a.get("stop",0)
            and not a.get("blockstun",0) and not b.get("stop",0) and max(a["y"],b["y"])<=.12
            and not s.get("pending_input") and not s.get("rush_path")
            and not s.get("saihasho_active") and not s.get("ingrid_projectile_guard"))


def options(s, phase):
    choices = combat_options(s,phase)
    a,b = s["p1"],s["p2"]
    if (b["id"]==JAMIE_ID and "walk" in choices and choices.keys()<={"walk","stand_guard","guard","retreat","rush"}
            and not raw_rush_allowed(s,"rush")
            and b["life"]<=1500 and a["life"]>b["life"] and abs(b["x"])>=WALL_NEAR
            and b["x"]*(b["x"]-a["x"])>0 and 0<b["move"]<17):
        if gap(s)>1.80 and open_ground(s) and not s.get("walk_repress") and not s.get("after_throw_tech"):
            return {"walk":1}
        return {"bait_guard":1}
    if "rush" in choices and marisa_follow_retreat(s):
        return {"walk":1}
    if ("walk" in choices and b["id"]==MARISA_ID and b["move"]==5 and 0<=b.get("move_frame",-1)<INPUT_DELAY
            and abs(b["x"])>=WALL_NEAR and gap(s)<=THROW_REACH and not s.get("fan_in_flight")):
        return {"guard":1}
    if (b["id"]==MANON_ID and phase in ("react","after_block","approach_check")
            and "intercept" in choices and b["move"]==13 and b.get("input_bits")== (8 if b["x"]>a["x"] else 4)
            and abs(b["x"])>=WALL_NEAR and CLOSE<gap(s)<=.94 and not s.get("fan_in_flight")):
        return {"bait_guard":1}
    if (b["id"]==BLANKA_ID and phase in ("react","after_block","approach_check")
            and b["move"]==5 and b["sa"]>=3 and b["hp"]<=.25 and a["hp"]>b["hp"]
            and back_near_wall(s) and 1.04<gap(s)<=1.48 and open_ground(s)
            and b.get("input_bits")==((8 if b["x"]>a["x"] else 4)|2)
            and set(choices)&{"walk","intercept","standing_medium","corner_advance","bait_guard"}):
        return {"bait_guard":1}
    guard=mai_strike_guard(s)
    if guard and ("guard" in choices or "stand_guard" in choices):
        if "drive_reversal" in choices:
            return {"drive_reversal":choices["drive_reversal"],guard:choices["guard"]}
        return {guard:1}
    if 330<=b["move"]<=344 and remaining(b)>4:
        for action in (*ASSIST_START,"intercept"):
            choices.pop(action,None)
        if not choices:
            choices["guard"] = 1
    if "walk" in choices and pressure_walk_window(s):
        choices={"walk":1}
    if back_near_wall(s):
        choices.pop("retreat",None)
        choices.pop("jump_back",None)
        if "stand_guard" in choices and hold_ground(s):
            choices["bait_guard"]=choices.get("bait_guard",0)+choices.pop("stand_guard")
    if cornered(s):
        if ("throw" in choices or "walk_throw" in choices) and throw_open(s) and not locked(s):
            return {"back_throw":1}
        if "walk" in choices and not locked(s) and not defending(s) and gap(s)>1.45:
            down = 330<=b["move"]<=342 and remaining(b)>=18
            neutral = 0<b["move"]<20 and not s.get("approaching") and gap(s)>=1.9
            if down or neutral:
                if "rush" in choices and (down or b["life"]<=1500):
                    choices = {"rush":3,"walk":1}
                else:
                    choices = {"walk":1}
    if "rush" in choices:
        # Split the existing rush budget so extra openers do not spend more drive.
        weight = choices["rush"]
        shelter = phase=="fan_pressure" or 120<=b["move"]<190
        can_throw = (0<b["move"]<17 or 120<=b["move"]<190 or 330<=b["move"]<=342)
        if b["id"]==JURI_ID and not (shelter or s.get("fan_in_flight") or 330<=b["move"]<=342):
            can_throw=False
        choices["rush_throw"] = weight*(.45 if shelter else .25) if can_throw else 0
        choices["rush_low"] = weight*(.30 if shelter else .50)
        overhead = weight*.18 if shelter or (b.get("input_bits") or 0)&2 else 0
        choices["rush"] = weight-choices["rush_throw"]-choices["rush_low"]-overhead
        if overhead:
            choices["rush_overhead"] = overhead
        if not can_throw:
            del choices["rush_throw"]
        for opener in RUSH_OPENERS:
            if opener in choices and not raw_rush_allowed(s,opener):
                del choices[opener]
    if s.get("walk_repress") or s.get("after_throw_tech"):
        steps=("walk","corner_advance","retreat") if s.get("after_throw_tech") else ("walk","corner_advance")
        for step in steps:
            if step in choices:
                choices["bait_guard"]=choices.get("bait_guard",0)+choices.pop(step)
    if (phase in ("react","after_block") and pressure_heavy_window(s)
            and set(choices)&{"intercept","walk","corner_advance","standing_medium"}):
        return {"heavy":1}
    if (phase in ("react","after_block") and standing_medium_window(s)
            and set(choices)&{"walk","corner_advance","bait_guard"}):
        return {"standing_medium":1}
    if phase in ("react","after_block","fan_setup") and len(choices)>1 and open_ground(s):
        # Only commit to actions that survived all of the matchup and spacing checks.
        # At long range, use a safe fan opening before walking into poke range.
        attacks={k:v for k,v in choices.items() if k in (*FAN_ACTIONS,"intercept","medium","light","throw")}
        if "intercept" in choices and gap(s)<=1.04:
            attacks["medium"]=6
        if attacks:
            return attacks
        if "walk" in choices and gap(s)>POKE_RANGE:
            return {k:v for k,v in choices.items() if k=="walk" or k in RUSH_OPENERS}
    return choices


def combat_options(s, phase):
    a, b = s["p1"], s["p2"]
    area = zone(s)
    response = throw_response(s)
    if response:
        return {response:1}
    response = impact_response(s)
    if response:
        return {response:1}
    response = parry_punish(s)
    if response:
        return {response:1}
    if b["id"]==ZANGIEF_ID:
        if (s.get("zangief_approach_until",-1)>=s["frame"] and 0<b["move"]<17
                and gap(s)<=1.43 and not b.get("hitstun",0) and not b.get("blockstun",0)
                and not s.get("rush_path") and not s.get("fan_in_flight")):
            return {"guard":1}
        if (b["move"]==682 and a.get("blocked_move")==682 and a.get("blockstun",0)>=8
                and remaining(b)<=16):
            return {"guard":1}
    if b["id"]==ZANGIEF_ID and b["move"] in ZANGIEF_GUARD_RANGE:
        if b["move"]==621 and a.get("blocked_move")==621 and a.get("blockstun",0)>=8:
            # This single blocked 2MP recovered in time to block Mai's Drive Reversal.
            return {"guard":1}
        if mai_strike_guard(s):
            parry=contact_parry(s) if b["move"] in (600,621) else None
            return {parry or "guard":1}
    if b["id"]==JAMIE_ID:
        if (a["move"]==1032 and 0<remaining(a)<=INPUT_DELAY and 0<b["move"]<17
                and max(a["y"],b["y"])<=.12 and gap(s)<=1.04 and not s.get("fan_in_flight")
                and not b.get("hitstun",0) and not b.get("blockstun",0)):
            return {"guard":1}
        if b["move"] in JAMIE_GUARD_MOVES:
            stance=mai_strike_guard(s)
            if stance:
                if b["move"]==617:
                    stance=contact_parry(s) or stance
                return {stance:1}
        if ((330<=a["move"]<=344 or s.get("mai_just_rose")) and b["move"] in (13,17)
                and gap(s)<=1.04 and b["y"]<=.12 and not b.get("hitstun",0) and not b.get("blockstun",0)):
            return {"guard":1}
    if b["id"]==MARISA_ID:
        stance=mai_strike_guard(s)
        if stance:
            parry_window=(b["move"] in (600,604,613,625) or b["move"]==615
                          and not s.get("marisa_after_retreat") and a["move"] not in (18,159))
            parry=contact_parry(s) if parry_window else None
            return {parry or stance:1}
        if (not s.get("fan_in_flight") and not b.get("hitstun",0) and not b.get("blockstun",0)
                and (330<=a["move"]<=344 or s.get("mai_just_rose")) and back_near_wall(s)
                and gap(s)<=MARISA_GUARD_RANGE[621] and (0<b["move"]<20 or b["move"]==516) and b["y"]<=.12):
            return {"guard":1}
        if THROW_REACH<gap(s)<=1.38 and marisa_walk_throw_late(s):
            return {"guard":1}
        if (phase=="after_block" and s.get("burnout") and 120<=a["move"]<190 and a.get("blockstun",0)>0
                and b["move"]==5 and 0<=b.get("move_frame",-1)<INPUT_DELAY and 1.45<gap(s)<=2.00):
            return {"guard":1}
    if b["id"]==BLANKA_ID:
        if b["move"]==873 and contact_parry(s):
            return {"timed_parry":1}
        stance=mai_strike_guard(s)
        if stance:
            parry=contact_parry(s) if b["move"] in (602,609,611,625) else None
            return {parry or stance:1}
        if ((b["move"]==17 and gap(s)<=1.04 or b["move"]==13 and gap(s)<=POKE_RANGE
                or b["move"]==9 and cornered(s) and gap(s)<=NORMALS[BLANKA_ID,625].reach)
                and (330<=a["move"]<=344 or s.get("mai_just_rose"))
                and not s.get("fan_in_flight") and not b.get("hitstun",0) and not b.get("blockstun",0)):
            return {"bait_guard":1}
    if b["move"]==impact_start_motion(b["id"]) and 0<=b.get("move_frame",-1)<14 and gap(s)<=2.15 and a["drive"]<1.5:
        return {"stand_guard":1}
    if b["id"]==DEE_JAY_ID and b["move"] in DEE_JAY_FOLLOWUPS:
        stance=mai_strike_guard(s)
        if stance:
            return {stance:1}
    if b["id"]==CAMMY_ID and b["move"] in CAMMY_GUARD_NORMALS and not a.get("blockstun",0) and mai_strike_guard(s):
        response=contact_parry(s) if b["move"] in (606,609) else None
        return {response or "guard":1}
    if b["id"]==LUKE_ID and b["move"] in (623,629,634) and not a.get("blockstun",0) and mai_strike_guard(s):
        # A correctly directed tap parry may still be available on a normal.
        # Keep crouch guard throughout a rush low, including its startup.
        response=None if s.get("rush_path") else contact_parry(s)
        return {response or "guard":1}
    if phase == "punish":
        punish = punish_action(s,s.get("recent_block",False))
        if punish:
            return {punish:1}
    if (b["id"]==CAMMY_ID and (330<=a["move"]<=344 or s.get("mai_just_rose"))
            and 0<b["move"]<17 and gap(s)<=1.04 and not s.get("fan_in_flight")
            and not a["combo"] and not b.get("hitstun",0) and not b.get("blockstun",0)):
        return {"bait_guard":1}
    if b["id"]==GUILE_ID and b["move"] in (621,626,639):
        stance=mai_strike_guard(s)
        if stance:
            response=contact_parry(s) if b["move"]!=639 else None
            return {response or stance:1}
    if b["id"]==AKUMA_ID and b["move"] in (614,661):
        stance=mai_strike_guard(s)
        if stance:
            response=contact_parry(s) if b["move"]==614 else None
            return {response or stance:1}
    until=jp_embrace_frames_left(s)
    if until is not None and until>=0 and gap(s)>POKE_RANGE and a["y"]<=.12:
        return {"guard":1}
    projectile_guard=jp_projectile_guard(s)
    if projectile_guard:
        return {projectile_guard:1}
    if b["id"]==RYU_ID and gap(s)<=1.45:
        if b["move"]==936:
            return {"guard":1}
        if (b["move"]==344 and remaining(b)<=8 and ryu_low_life_lead(s)
                and b["drive"]>=2 and not s.get("opponent_burnout")):
            return {"bait_guard":1}
    if raw_impact_window(s):
        return {"raw_di":1}
    if (s.get("di_wall_followup") and b["move"]==353 and gap(s)>1.35
            and a["move"]<200 and not locked(s) and not defending(s)):
        return {"walk":1}
    if phase=="take_turn":
        response=take_turn(s)
        if response:
            return {response:1}
    if dhalsim_air_teleport(s):
        return {"stand_guard":1}
    if guile_retreat_watch(s):
        return {"bait_guard":1}
    if guard_saihasho(s) or s.get("ingrid_projectile_guard") or s.get("dhalsim_fire_guard") or s.get("guile_boom_guard") or s.get("akuma_fire_guard"):
        return {"bait_guard":1}
    if dhalsim_long_strike(s) and gap(s)>POKE_RANGE:
        return {contact_parry(s) or "guard":1}
    if reclaim_space(s):
        return {"corner_advance":1}
    if (b["id"],b["move"])==(13,1000):
        punish = punish_action(s,False)
        if punish:
            return {punish:1}
        if (b.get("move_frame",0)>=26 and 1.43<gap(s)<=2.25 and remaining(b)>=22 and not defending(s)
                and not locked(s) and not (480<=a["move"]<490 and remaining(a)>3)):
            return {"walk":1}
        return {"guard":1}
    if b["id"]==13 and b["move"] in (480,489):
        if throw_open(s):
            return {"back_throw" if cornered(s) else "throw":1}
        if approach_throw(s):
            return {"walk_throw":1}
    level = aki_super(s)
    if level:
        if (level != 2 and not b.get("stop",0) and b.get("move_frame",0) >= 13 and remaining(b) >= 26
                and POKE_RANGE < gap(s) <= 2.1 and not defending(s)):
            return {"walk":1}
        return {"guard":1}
    if (cornered(s) and can_spend(s,2) and a.get("hitstun",0) == 0 and a.get("blockstun",0) >= 8
            and gap(s) <= 1.35 and b.get("move",0) >= 600 and remaining(b) >= 15):
        return {"drive_reversal": 9, "guard": 2}
    if can_walk_under(s):
        return {"walk_under":1}
    if jump_threat(s):
        return {"anti_air":1} if anti_air_window(s) else {"stand_guard":1}
    if jump_warning(s):
        return {"stand_guard":1}
    precise = contact_parry(s)
    if precise and not startup_check(s) and not rush_check(s):
        return {precise:1}
    if s.get("rush_path"):
        return rush_options(s)
    if defending(s):
        if b["id"]==13 and b["move"] in (629,630,634,637,626,667):
            return {"stand_guard" if b["move"]==667 else "guard":1}
        return {"stand_guard": 7, "guard": 1} if b["y"] > 0.15 else {"guard": 7, "stand_guard": 2}
    if 480<=a["move"]<490 and remaining(a)>3:
        return {"guard":1}
    check = startup_check(s)
    if check:
        return {check:1}
    if s.get("pending_input") and gap(s)<=1.45:
        return {"bait_guard":1}
    followup = fan_followup(s,phase)
    if followup:
        return followup
    if risky_neutral_poke(s,phase):
        if b["id"] in (JP_ID,GUILE_ID):
            if b["move"]==9 or b["id"]==GUILE_ID and gap(s)<=THROW_REACH and b.get("move_frame",0)<8:
                return {"bait_guard":1}
            if throw_open(s):
                return {"back_throw" if cornered(s) else "throw":1}
            return {"walk":1,"bait_guard":1}
        return {"bait_guard":1}
    check = check_approach(s)
    if check:
        return {check:1}
    if b["id"]==ZANGIEF_ID and b["move"] in SPD_START and b.get("move_frame",-1)>=8:
        if 1.43<gap(s)<=2.25 and remaining(b)>=24:
            return {"walk":1}
        return {"guard":1}
    if (b["id"]==ZANGIEF_ID and 0<b["move"]<17 and not a["combo"]
            and not b.get("hitstun",0) and gap(s)<=2.45):
        # Leave the grab zone without a dash commitment. From the corner,
        # hold position and keep the fast throw/strike checks available.
        if not cornered(s):
            return {"stand_guard":1} if gap(s)<=SPD_BUFFER else {"bait_guard":1}
        return {"bait_guard":1}
    attempt = pressure_throw(s,phase)
    if attempt:
        return {attempt:1}
    if (phase!="punish" and (a.get("blockstun",0) or 500<=a["move"]<520)
            and 0<b["move"]<20 and gap(s)<=POKE_RANGE):
        return {"bait_guard":1}
    if (phase=="after_block" and b["id"]==13 and b["move"] in AKI_RECOVERY
            and s.get("recent_block") and not punish_action(s,True)):
        return {"stand_guard" if b["move"]==667 else "guard":1}
    if sa3_window(s,phase):
        return {"sa3": 1}
    if sa2_finish_window(s):
        return {"sa2":1}
    if jab_window(s):
        return {"interrupt_jab": 1}
    if phase == "after_block" and medium_punish(s):
        return {"medium": 8, "guard": 2}
    if phase == "after_our_blocked_hit" and approach_throw(s):
        if throw_open(s):
            return {"back_throw" if cornered(s) else "throw":8,"light":3}
        return {"walk_throw": 5,"light": 2} if gap(s) <= CLOSE else {"walk_throw": 1}
    if poke_window(s,phase):
        if b["id"]==MAI_ID and 0<b["move"]<17 and b.get("move_frame",0)<3 and phase in ("after_block","react","approach_check"):
            return {"bait_guard":1}
        if (b["id"]==13 and b["move"]==9 and s.get("approaching") and gap(s)<=1.12
                and 0<=b.get("move_frame",-1)<=5 and phase in ("after_block","react")):
            return {"bait_guard":1}
        if (s.get("poke_risk") or (0<=b.get("move_frame",0)<=2 and not s.get("approaching")
                                    and gap(s)>0.90)) and 0 < b["move"] < 20:
            return {"bait_guard":1}
        if s.get("approaching") or safe_punish(s,phase):
            return {"intercept": 1}
        if approach_throw(s) and (cornered(s) and b.get("move_frame",0)>=4 or phase=="after_our_blocked_hit"):
            return {"intercept": 6,"walk_throw": 4}
        return {"intercept": 8,"walk": 2}
    weights = dict(MIX["close"]) if area == "close" else {"walk": 9, "stand_guard": 2}
    if area == "close":
        weights.update(stand_guard=2, guard=3, medium=4, light=3, retreat=1, jump_back=0.4)
    if phase == "after_block" and area == "close":
        weights.update(light=6, medium=8, throw=1)
    if area == "close" and safe_punish(s,phase):
        weights["heavy"] = 20
    if area == "close" and b.get("hitstun",0) > 14 and not a.get("combo",0):
        weights["heavy"] = 12
    if area == "close" and a.get("flames") in (0,1) and 1 <= a["sa"] < 3:
        weights["install"] = 5
    if ground_threat(s,phase):
        if b["id"]==JP_ID and ((b["move"]==600 and gap(s)<=1.67 and 0<=b.get("move_frame",-1)<8)
                                or (b["move"]==606 and gap(s)<=NORMALS[JP_ID,606].reach+.35
                                    and 0<=b.get("move_frame",-1)<10)):
            return {"guard":1}
        responses = {"guard": 8, "stand_guard": 2}
        if b["id"]==13:
            if b["move"] in (626,629,630,634,637):
                responses.pop("stand_guard")
            elif b["move"]==667:
                responses.pop("guard")
        if (area == "close" and phase == "after_block" and b["move"] == a.get("blocked_move")
                and not (b["id"]==13 and b["move"] in AKI_RECOVERY)
                and 6 <= remaining(b) < 15 and b.get("move_frame",0) >= 12 and not b.get("stop",0)):
            responses["light"] = 7
        if gap(s) > 1.2 and 0 <= b.get("move_frame",-1) <= 10:
            responses["retreat"] = 1
            if gap(s) >= 2.5 and b["move"] >= 900:
                responses["jump_back"] = 0.6
        return responses
    if area == "close":
        if delayed_tech_allowed(s):
            weights["tech"] = 0.6
        else:
            weights.pop("tech",None)
        if throw_open(s):
            weights["throw"] = 9
        else:
            weights.pop("throw",None)
    if b["y"] > 0.15:
        weights.pop("throw", None)
        weights.pop("tech", None)
        for key in ASSIST_START:
            weights.pop(key,None)
        weights["stand_guard"] = 5
    if area != "close":
        weights.update(retreat=0.5, guard=1.0)
        if phase not in ("after_block","after_our_blocked_hit") and fan_setup(s) and a["move"] not in (320,321):
            if jp_fan_recovery_safe(s,"fan"):
                weights["fan"] = 12 if 0<b["life"]<=550 else 7
            if charge_window(s,"held_fan") and jp_fan_recovery_safe(s,"held_fan"):
                weights["held_fan"] = 10 if a.get("flames") else 6
            if can_spend(s,2) and (b["id"]!=ZANGIEF_ID or gap(s)>=3.4 or 330<=b["move"]<=342):
                weights["od_fan"] = 4
                if a["drive"]>=4 and charge_window(s,"double_fan") and jp_fan_recovery_safe(s,"double_fan"):
                    weights["double_fan"] = 16
        neutral = (0<b["move"]<17 and not s.get("approaching")
                   and (b["id"]!=MAI_ID or s.get("fan_in_flight")))
        down = 330<=b["move"]<=342 and remaining(b)>=18
        if (POKE_RANGE<gap(s)<=2.4 and a["drive"]>=2.5 and not s.get("burnout")
                and a["move"]<200 and b["y"]<=0.12 and (neutral or down) and raw_rush_allowed(s)):
            weights["rush"] = 18 if down or b["life"]<=1500 else 7
    if area == "close" and safe_punish(s,phase):
        for level in (1, 2, 3):
            if a["sa"] >= level:
                weights[f"sa{level}"] = 2 if phase == "after_block" or b["hp"] < 0.3 else 0.8
    if area == "close" and phase == "after_block" and "heavy" in weights and a["sa"] >= 3:
        weights["heavy"] *= 2
    return weights


def inputs(action, toward, s=None):
    back = "left" if toward == "right" else "right"
    if action=="stand_guard" and s is not None and dhalsim_air_teleport(s):
        return [(recovery_guard(s),1)]
    if action=="throw":
        return [(("throw",),3),((back,"down"),6)]
    if action in ("light", "medium", "tech", "guard"):
        return sequence(action, toward)
    if action == "break_throw":
        return [((back,"throw"),3),((back,"down"),5)]
    if action == "jump_grab":
        if s is not None and (s["p2"]["id"],s["p2"]["move"])==(ZANGIEF_ID,ZANGIEF_RUNNING_GRAB):
            return [(("up",),max(5,s["p1"].get("blockstun",0)+INPUT_DELAY+1))]
        if s is not None and s["p2"]["id"]==MANON_ID:
            return [(("up",),max(5,s["p1"].get("blockstun",0)+INPUT_DELAY+1))]
        if s is not None and s["p2"]["id"]==JP_ID:
            a=s["p1"]
            recovery=remaining(a) if a["move"]==482 else a.get("blockstun",0)
            return [(("up",),max(5,recovery+INPUT_DELAY+1))]
        if s is not None and s["p2"]["id"]==HONDA_ID:
            a=s["p1"]
            recovery=max(a.get("hitstun",0),remaining(a)) if a["move"]==218 else a.get("blockstun",0)
            return [(("up",),max(5,recovery+INPUT_DELAY))]
        return [(("up",),5)]
    if action == "back_throw":
        return [((back,"throw"),3),((back,"down"),14)]
    if action == "drive_reversal":
        return [((toward,"di"),3),((back,"down"),12)]
    if action in ("counter_di","raw_di"):
        return [(("di",),3),((back,"down"),6)]
    if action=="impact_sa1":
        return [(("heavy","special"),3),((back,"down"),6)]
    if action=="impact_sa2":
        return [((back,"heavy","special"),4),((back,"down"),6)]
    if action == "impact_parry":
        frames=max(3,28-s["p2"]["move_frame"]) if s else 26
        return [((back,"parry"),frames),((back,"down"),3)]
    if action in ("timed_parry","timed_parry_low"):
        controls = (back,"down","parry") if action=="timed_parry_low" else (back,"parry")
        return [(controls,3),(controls[:-1],3)]
    if action == "jump_over_di":
        if s and s["p2"]["id"]==MARISA_ID and s.get("burnout"):
            return [(("up",),max(4,s["p1"].get("blockstun",0)+INPUT_DELAY+1)),((back,),12)]
        return [(("up",),4),((back,),12)]
    if action == "bait_guard":
        return [((back,"down"),6)]
    if action == "sa3":
        return [(("down","heavy","special"),3),((back,"down"),12)]
    if action.startswith("sa"):
        prefix = {"sa1": (), "sa2": (back,), "sa3": ("down",)}[action]
        return [(prefix, 2), ((*prefix, "heavy", "special"), 3), ((), 75)]
    return {
        "walk": [((toward,), 10)],
        "corner_advance": [((toward,), 6)],
        "walk_under": [((toward,), 6)],
        "stand_guard": [((back,), 15)],
        "retreat": [((back,), 2), ((), 2), ((back,), 3), ((), 14)],
        "jump_back": [(("up", back), 4), ((), 35)],
        "parry": [(("parry",), 10), ((), 12)],
        "anti_air": [((toward, "special"), 3), ((back,), 4)],
    }[action]


def damage(first, last):
    return tuple(last[p]["lost"] - first[p]["lost"] for p in ("p2", "p1"))


class Notebook:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS rounds(
                id INTEGER PRIMARY KEY, started REAL, complete_start INTEGER,
                mode INTEGER, opponent INTEGER, dealt INTEGER DEFAULT 0,
                taken INTEGER DEFAULT 0, result TEXT DEFAULT 'open', flawless INTEGER DEFAULT NULL);
            CREATE TABLE IF NOT EXISTS exchanges(
                id INTEGER PRIMARY KEY, round_id INTEGER, fighter INTEGER, move INTEGER,
                zone TEXT, phase TEXT, drive INTEGER, sa INTEGER, action TEXT,
                dealt INTEGER, taken INTEGER, blocked INTEGER, was_blocked INTEGER,
                drive_spent REAL, sa_spent REAL, reward REAL,
                before_json TEXT, after_json TEXT, events_json TEXT);
            CREATE INDEX IF NOT EXISTS response_lookup ON exchanges(fighter, move, zone, phase, action);
            CREATE TABLE IF NOT EXISTS defense_observations(
                exchange_id INTEGER, fighter INTEGER, move INTEGER, zone TEXT, action TEXT,
                taken INTEGER, blocks INTEGER, score REAL);
            CREATE INDEX IF NOT EXISTS defense_lookup ON defense_observations(fighter,move,zone);
            CREATE TABLE IF NOT EXISTS combo_routes(exchange_id INTEGER PRIMARY KEY,
                outcome TEXT, max_hits INTEGER, confirmed_damage INTEGER);
            CREATE TABLE IF NOT EXISTS recipe_attempts(exchange_id INTEGER PRIMARY KEY,
                context TEXT, recipe TEXT, extra_damage INTEGER, clipped INTEGER);
            CREATE TABLE IF NOT EXISTS conversion_routes(exchange_id INTEGER PRIMARY KEY,
                context TEXT, branch TEXT, comparable INTEGER, rush_started INTEGER);
            CREATE INDEX IF NOT EXISTS conversion_context ON conversion_routes(context,comparable,branch);
            CREATE TABLE IF NOT EXISTS system_events(round_id INTEGER, frame INTEGER, fighter INTEGER,
                move INTEGER, event TEXT, PRIMARY KEY(round_id,frame,event));
            CREATE TABLE IF NOT EXISTS incoming_damage_samples(
                round_id INTEGER, previous_frame INTEGER, frame INTEGER,
                previous_life INTEGER, life INTEGER, previous_mai_move INTEGER, mai_move INTEGER,
                previous_enemy_move INTEGER, previous_enemy_move_frame INTEGER,
                enemy_move INTEGER, enemy_move_frame INTEGER, enemy_combo INTEGER,
                PRIMARY KEY(round_id,frame));
            CREATE TABLE IF NOT EXISTS sa3_attempts(exchange_id INTEGER PRIMARY KEY, activated INTEGER);
            CREATE TABLE IF NOT EXISTS throw_results(exchange_id INTEGER PRIMARY KEY, outcome TEXT);
            CREATE TABLE IF NOT EXISTS input_reads(pattern TEXT, move INTEGER);
            CREATE TABLE IF NOT EXISTS rush_attacks(fighter INTEGER, path TEXT, zone TEXT,
                move INTEGER, seen INTEGER DEFAULT 0, contacts INTEGER DEFAULT 0, earliest INTEGER,
                PRIMARY KEY(fighter,path,zone));
        """)
        self.first = self.last = None
        self.round_id = None
        self.ko_key = None
        self.between_rounds = False
        self.input_edge_frame = None
        self.edge_pattern = None
        self.input_history = {}
        self.new_reads = []
        for pattern,move in reversed(self.db.execute("SELECT pattern,move FROM input_reads ORDER BY rowid DESC LIMIT 4000").fetchall()):
            self.input_history.setdefault(pattern,deque(maxlen=24)).append(move)
        self.last_block = None
        self.reversal_review = None
        self.our_block_frame = self.approach_until = None
        self.exhausted = False
        self.opponent_exhausted = False
        self.flames = None
        self.fan_frame = self.cover_frame = None
        self.fan_request = self.fan_action = self.cover_kind = None
        self.contact_frames = {}
        self.precise_contacts = {}
        self.poke_history = {}
        self.parry_delays = deque(maxlen=24)
        for raw,log in reversed(self.db.execute("""SELECT before_json,events_json FROM exchanges
                WHERE action IN ('timed_parry','timed_parry_low') ORDER BY id DESC LIMIT 60""").fetchall()):
            self.learn_parry_delay(json.loads(raw),json.loads(log))
        self.last_bait = None
        self.di_hit_frame = None
        self.wall_impact_frame = None
        self.perfect_contact = None
        self.rush_path = None
        self.rush_key = None
        self.rush_timings = {(f,p,z):(n,t) for f,p,z,n,t in self.db.execute(
            "SELECT fighter,path,zone,contacts,earliest FROM rush_attacks WHERE contacts>0")}
        self.previous_rush_scores = self.load_rush_responses()
        self.recent_rush_openers = {}
        self.rush_damage = {}
        self.recipe_damage={}
        self.recipe_counts={}
        self.load_recorded_recipes()
        for context,recipe,extra,clipped,opener in self.db.execute("""SELECT context,recipe,extra_damage,clipped,
                confirmed_damage-extra_damage FROM recipe_attempts LEFT JOIN combo_routes USING(exchange_id)
                ORDER BY exchange_id"""):
            self.remember_recipe(distinguish_scaled_kick(context,opener),recipe,extra,clipped)
        for fighter,raw,log in self.db.execute("""SELECT fighter,before_json,events_json
                FROM conversion_routes JOIN exchanges ON id=exchange_id
                WHERE branch='drive_tc' ORDER BY exchange_id"""):
            self.learn_rush_damage(fighter,json.loads(raw),json.loads(log))
        for raw,outcome,taken in self.db.execute("""SELECT before_json,outcome,taken
                FROM exchanges JOIN combo_routes ON exchanges.id=exchange_id
                WHERE action='intercept' ORDER BY exchanges.id"""):
            self.learn_poke(json.loads(raw),outcome,taken)
        for raw,log in self.db.execute("""SELECT before_json,events_json FROM exchanges
                WHERE json_extract(before_json,'$.p2.move_frame') BETWEEN 0 AND 4
                AND json_extract(before_json,'$.p2.move') BETWEEN 600 AND 649"""):
            self.learn_contact(json.loads(raw),json.loads(log))
        for fighter,log in self.db.execute("""SELECT fighter,events_json FROM exchanges
                WHERE blocked>0"""):
            self.learn_block_frames(fighter,json.loads(log))

    def load_recorded_recipes(self):
        # Reuse old confirmed routes only when the opener's hit and distance
        # are present. A previous "short" route can denote several different inputs.
        rows=self.db.execute("""SELECT phase,before_json,events_json,branch,confirmed_damage
                FROM conversion_routes v JOIN exchanges e ON e.id=v.exchange_id
                JOIN combo_routes c ON c.exchange_id=e.id
                WHERE branch IN ('drive','drive_tc','od_juggle','stock_medium','heavy_ryu','sa1','sa2','shinobi_sa3')
                AND NOT EXISTS (SELECT 1 FROM recipe_attempts p WHERE p.exchange_id=e.id)
                AND confirmed_damage>0 AND json_extract(after_json,'$.p2.life')>0
                ORDER BY e.id""")
        for phase,raw,log,branch,damage_done in rows:
            s=json.loads(raw)
            a,b=s["p1"],s["p2"]
            for e in json.loads(log):
                if len(e)<10 or e[9]<=a["combo"] or e[6]>=b["life"]:
                    continue
                if (e[1] in (605,613,614,615,616,623) and len(e)>=12
                        and isinstance(e[11],dict) and e[11].get("gap") is not None):
                    context=recipe_context(e[1],e[11]["gap"],b["x"],e[10],e[3],e[4],
                                           e[5]/a["max_life"],phase)
                    context=distinguish_scaled_kick(context,b["life"]-e[6])
                    self.remember_recipe(context,branch,
                                         max(0,damage_done-(b["life"]-e[6])))
                break

    def remember_recipe(self,context,recipe,extra,clipped=False):
        key=context,recipe
        self.recipe_counts[key]=self.recipe_counts.get(key,0)+1
        if not clipped:
            self.recipe_damage.setdefault(key,deque(maxlen=12)).append(extra)

    def pick_recipe(self,s,context,candidates,*,practice=False):
        samples={r:self.recipe_damage.get((context,r),()) for r in candidates}
        drills=[r for r in candidates if r.startswith(("fan_pc_","double_drc_","drc_","od_bee_"))]
        # Rare full-meter or PC openings get a high-damage route first.
        # Counts still take precedence, so a training session also drills the no-SA ender.
        preferred=sorted(drills,key=lambda r:(r.startswith("fan_pc_"),r.startswith("double_drc_"),
                                               r.endswith(("ca","sa3")),r.endswith("sa2"),r.endswith("sa1")),reverse=True)
        order=preferred+[r for r in candidates if r not in drills]
        # Rotate legal recipes in training. In matches, use demonstrated extra
        # damage, including dropped follow-ups (zero). Preserve the default
        # route order when the current situation has no practice history.
        if practice and s["mode"]==2:
            # Test different combo starters before repeatedly changing only
            # the end of a route whose link might still be dropping.
            families={r:r.rsplit("_",1)[0].removesuffix("_no") if r in drills else r for r in order}
            family_counts={}
            for r,family in families.items():
                family_counts[family]=family_counts.get(family,0)+self.recipe_counts.get((context,r),0)
            return min(order,key=lambda r:(self.recipe_counts.get((context,r),0),family_counts[families[r]]))
        def drive_cost(recipe):
            if recipe.startswith("double_drc_"):
                return 6
            if recipe=="od_bee_sa2":
                return 4
            if recipe.startswith("drc_") or recipe in ("drive","drive_tc"):
                return 3
            return 2 if recipe.startswith(("od_","fan_pc_")) else 0

        def score(recipe):
            return sum(samples[recipe])/len(samples[recipe]),-drive_cost(recipe)

        fields=json.loads(context) if context.startswith("[") else None
        scaled_kick=bool(fields and fields[0]==[623,300])
        if scaled_kick:
            # Against Marisa, retain enough Drive for a counter-DI and the
            # usual defensive reserve after a nonlethal, scaled 2MK punish.
            protect_drive=(s["p2"]["id"]==MARISA_ID and s["mode"] in (3,4) and fields[-1] is True
                           and s["p1"]["drive"]-3 < 1+DRIVE_RESERVE)
            if protect_drive and "light_ryu" in candidates and len(samples["light_ryu"])<2:
                # The direct special spends no Drive. Reuse its observations
                # from the other Drive bracket with all other conditions equal.
                other_drive=fields.copy()
                other_drive[4]=not other_drive[4]
                alternate=self.recipe_damage.get((json.dumps(other_drive),"light_ryu"),())
                samples["light_ryu"]=tuple(samples["light_ryu"])+tuple(alternate)
            lethal=[r for r in candidates if len(samples[r])>=2 and min(samples[r])>=s["p2"]["life"]]
            if lethal:
                return min(lethal,key=drive_cost)
            if protect_drive:
                free=[score(r)[0] for r in candidates if drive_cost(r)==0 and len(samples[r])>=2]
                if free:
                    # Policy threshold for breaking the reserve, in additional
                    # confirmed damage per bar over the best measured free route.
                    candidates=[r for r in candidates if drive_cost(r)<3 or
                                len(samples[r])>=2 and score(r)[0]>=max(free)+200*drive_cost(r)]
            if any(drive_cost(r)==0 for r in candidates):
                candidates=[r for r in candidates if drive_cost(r)==0 or can_spend(s,drive_cost(r))]
        proven=[r for r in candidates if len(samples[r])>=2]
        if proven:
            best=max(proven,key=score)
            if any(samples[best]):
                # The same damage has also been reached without spending Drive.
                cheaper=[r for r in candidates if samples[r] and drive_cost(r)<drive_cost(best)
                         and min(samples[r])>=score(best)[0]]
                if cheaper:
                    return max(cheaper,key=score)
            if any(samples[best]) or len(proven)==len(candidates):
                return best
        # A heavy or crouching medium kick has the same direct DRC input
        # on a grounded punish. Reuse drills at matching range and resources
        # when this punish has too few samples to rank its routes.
        if s["p1"]["move"] in (605,623) and fields:
            if fields[-1] is True:
                fields[-1]=False
                drill_context=json.dumps(fields)
                common={r:self.recipe_damage.get((drill_context,r),()) for r in candidates
                        if r.startswith(("drc_","double_drc_")) and r not in proven}
                practiced=[r for r,v in common.items() if len(v)>=2 and min(v)>0]
                if practiced:
                    return max(practiced,key=lambda r:sum(common[r])/len(common[r]))
        recorded=[r for r in candidates if samples[r] and any(samples[r])]
        if recorded:
            return max(recorded,key=score)
        if ("manual_light_ryu" in candidates and not samples["manual_light_ryu"] and not drills
                and not any(r in candidates for r in ("shinobi_sa3","sa2","sa1","stock_medium","heavy_ryu"))):
            return "manual_light_ryu"
        # In a sparring match an untested OD launch should not displace a
        # direct special. A funded single DRC can carry the strongest ender.
        fallback=([r for r in preferred if r in candidates and r.startswith("drc_") and not scaled_kick]
                  +[r for r in candidates if drive_cost(r)==0]+[r for r in order if r in candidates])
        return min(fallback,key=lambda r:bool(samples[r]) and not any(samples[r]))

    def learn_rush_damage(self,fighter,start,events):
        # Count only extra life lost in the same combo through the target kick.
        # SA, a later punish and training-mode life refills cannot inflate it.
        contact=None
        followup=0
        for e in events:
            if len(e)<10:
                return
            if contact is None:
                if (e[1] in (601,605,616,623) and e[9]>start["p1"]["combo"]
                        and e[6]<start["p2"]["life"]):
                    contact=e
                    peak=e[9]
            elif e[9]<peak or e[6]>contact[6] or e[1]>=1200:
                break
            else:
                peak=e[9]
                if e[1] in (643,644,645):
                    followup=max(followup,contact[6]-e[6])
        if contact:
            key=(fighter,contact[1],contact[9],start["p2"]["life"]-contact[6])
            self.rush_damage.setdefault(key,deque(maxlen=6)).append(followup)

    @staticmethod
    def conversion_context(s,action,phase):
        a,b = s["p1"],s["p2"]
        key = [b["id"],action,phase=="punish",zone(s),a["sa"]>=3,
                           a["sa"]>=3 and a["life"]<=a["max_life"]*.25,
                           bool(a.get("flames")),abs(b["x"])>=WALL_NEAR]
        if a.get("flames"):
            key.extend((int(a["sa"]),a["flames"]>=2))
        return json.dumps(key)

    def prefer_extension(self,s,action,phase):
        if action not in GROUND_STARTERS:
            return False
        context = self.conversion_context(s,action,phase)
        scores = {branch:(n,average) for branch,n,average in self.db.execute("""
            SELECT CASE WHEN branch IN ('drive','drive_tc') THEN 'drive' ELSE 'short' END AS family,
                COUNT(*),AVG(confirmed_damage) FROM (
                SELECT branch,confirmed_damage FROM conversion_routes
                JOIN combo_routes USING(exchange_id) JOIN exchanges ON exchanges.id=exchange_id
                WHERE context=? AND comparable=1 AND exchanges.drive=? AND exchanges.sa=?
                ORDER BY exchange_id DESC LIMIT 60) GROUP BY family""",
                (context,int(s["p1"]["drive"]),int(s["p1"]["sa"])))}
        n_drive,drive = scores.get("drive",(0,0))
        n_short,short = scores.get("short",(0,0))
        if n_drive<2 and n_short<2 and s["p1"]["sa"]>=2:
            # Resolve at contact, when range and the OD-to-super cancel are known.
            return None
        if n_drive < 2:
            return True
        if n_short < 2:
            return False
        return drive >= short

    @staticmethod
    def poke_context(s):
        a,b = s["p1"],s["p2"]
        if not CLOSE < gap(s) <= POKE_RANGE or not 0 < b["move"] < 20:
            return None
        frame = b.get("move_frame",0)
        return (b["id"],b["move"],gap(s)>=1.20,cornered(s),s.get("approaching",False),
                min(2,(frame+3)//6))

    def learn_poke(self,s,outcome,taken):
        key = self.poke_context(s)
        if key is not None:
            attempts = self.poke_history.setdefault(key,deque(maxlen=8))
            punished=(outcome=="blocked" and s["p2"]["id"] in (MANON_ID,JAMIE_ID))
            attempts.append((outcome=="interrupted" or punished) and taken>=100)

    def learn_contact(self,s,events):
        b = s["p2"]
        start = b.get("move_frame",-1)
        if (not 600 <= b["move"] < 650 or not 0 <= start <= 4 or b["y"] > 0.12
                or b.get("stop",0) or b.get("combo",0) or gap(s) > 1.6):
            return
        for prev,cur in zip(events,events[1:]):
            if len(cur) < 8 or len(prev) < 8 or cur[2] != b["move"]:
                break
            if prev[5]-cur[5] >= 100 or cur[7] > prev[7]:
                contact = start + cur[0]-s["frame"]
                if 0 < contact <= 30:
                    key = (b["id"],b["move"])
                    n,earliest = self.contact_frames.get(key,(0,contact))
                    self.contact_frames[key] = n+1,min(earliest,contact)
                    # First hit reactions. Block contacts are learned independently,
                    # including attacks which started partway through a guard.
                    prev_detail = prev[11] if len(prev)>11 else None
                    if (prev[2]==cur[2] and cur[0]-prev[0]==1 and isinstance(prev_detail,dict)
                            and cur[7]==prev[7] and 200<=cur[1]<350 and prev[1]!=cur[1]
                            and isinstance(prev_detail.get("target_frame"),int)):
                        last_frame = prev_detail["target_frame"]
                        if 0<=last_frame<30:
                            count,first = self.precise_contacts.get(key,(0,last_frame))
                            self.precise_contacts[key] = count+1,min(first,last_frame)
                break

    def learn_block_frames(self,fighter,events):
        for prev,cur in zip(events,events[1:]):
            if (len(cur)<12 or not isinstance(cur[11],dict) or len(prev)<8
                    or not 600<=cur[2]<650 or cur[2]!=prev[2] or cur[0]-prev[0]!=1
                    or cur[7]<=prev[7]):
                continue
            detail = cur[11]
            frame = detail.get("target_frame")
            if (not isinstance(frame,int) or not 1<=frame<=30
                    or detail.get("target_y",1)>.12 or detail.get("gap",9)>1.6):
                continue
            key = (fighter,cur[2])
            n,earliest = self.precise_contacts.get(key,(0,frame-1))
            self.precise_contacts[key] = n+1,min(earliest,frame-1)

    def learn_parry_delay(self,start,events):
        if not 0<start["p1"]["move"]<200:
            return
        for before,after in zip(events,events[1:]):
            if after[1] in (480,489):
                delay=after[0]-start["frame"]
                if 0<after[0]-before[0]<=2 and 1<=delay<=6:
                    self.parry_delays.append(delay)
                return

    def pause(self):
        with self.db:
            self.save_reads()
        if self.round_id:
            with self.db:
                self.db.execute("UPDATE rounds SET dealt=?,taken=?,result='interrupted' WHERE id=?",
                                (*damage(self.first,self.last),self.round_id))
        self.round_id = self.first = self.last = self.ko_key = self.last_block = None
        self.reversal_review = None
        self.our_block_frame = self.approach_until = None
        self.flames = self.fan_frame = self.cover_frame = None
        self.fan_request = self.fan_action = self.cover_kind = None
        self.between_rounds = False
        self.edge_pattern = self.input_edge_frame = None

    def save_reads(self):
        if self.new_reads:
            self.db.executemany("INSERT INTO input_reads VALUES(?,?)",self.new_reads)
            self.new_reads.clear()

    def observe_input(self,s,prev):
        b,old = s["p2"],prev["p2"]
        bits,prior = b.get("input_bits"),old.get("input_bits")
        elapsed = s["frame"]-prev["frame"]
        neutral = 0<b["move"]<17 or 120<=b["move"]<190
        edge = bits & ~prior if bits is not None and prior is not None else 0
        age = s["frame"]-self.input_edge_frame if self.input_edge_frame is not None else 99
        if self.edge_pattern is not None and (not neutral or age>3 or edge or elapsed>3 or bits!=prior):
            if elapsed<=3:
                outcome = b["move"] if not neutral and age<=3 and b.get("move_frame",99)<=3 else 0
                self.input_history.setdefault(self.edge_pattern,deque(maxlen=24)).append(outcome)
                self.new_reads.append((self.edge_pattern,outcome))
            self.edge_pattern = self.input_edge_frame = None
        if neutral and edge and 0<elapsed<=3 and gap(s)<=1.5 and not defending(s):
            self.edge_pattern = json.dumps([b["id"],forward(s),b["move"],bits,edge])
            self.input_edge_frame = s["frame"]
        s["input_age"] = s["frame"]-self.input_edge_frame if self.input_edge_frame is not None else 99
        s["predicted_startup"] = None
        s["predicted_contact_frame"] = None
        fresh = neutral and s["input_age"]<=2
        if fresh:
            history = self.input_history.get(self.edge_pattern,())
            if len(history)>=6 and history.count(history[-1])>=.9*len(history):
                move = history[-1]
                count,first = self.precise_contacts.get((b["id"],move),(0,0))
                if b["id"]==13 and move in AKI_STARTUP:
                    s["predicted_startup"] = move
                elif (b["id"],move) in NORMALS:
                    s["predicted_startup"] = move
                    if count>=4:
                        s["predicted_contact_frame"] = first
                elif 600<=move<650 and count>=4:
                    s["predicted_startup"] = move
                    s["predicted_contact_frame"] = first
        s["pending_input"] = fresh and (b["id"]==13 or s["predicted_startup"] is not None)

    def load_rush_responses(self):
        # Old exchanges have action transitions and damage, but lack individual
        # action-frame timestamps. Reuse their rewards, never infer contact frames.
        scores = {}
        last_round = last_frame = last_move = path = None
        rows = self.db.execute("""SELECT round_id,fighter,move,zone,phase,action,reward,events_json FROM
            (SELECT id,round_id,fighter,move,zone,phase,action,reward,events_json FROM exchanges
             ORDER BY id DESC LIMIT 1800) ORDER BY id""")
        for rid,fighter,move,area,phase,action,reward,raw in rows:
            for index,event in enumerate(json.loads(raw)):
                frame,enemy = event[0],event[2]
                if rid!=last_round or index==0 and (last_frame is None or not 0<=frame-last_frame<=4):
                    path = last_move = None
                if enemy!=last_move:
                    path = next_rush_path(path,fighter,enemy)
                if index==0 and path and move==enemy and not phase.startswith("rush_"):
                    key = fighter,path,move,area,action
                    total,n = scores.get(key,(0,0))
                    scores[key] = total+reward,n+1
                last_round,last_frame,last_move = rid,frame,enemy
        return scores

    def observe_rush(self,s,prev):
        a,b = s["p1"],s["p2"]
        move = b["move"]
        mf = b.get("move_frame",-1)
        pair = RUSH_MOVES.get(b["id"],())
        s["rush_to_contact"] = 0
        if move in pair:
            self.rush_path = next_rush_path(None,b["id"],move)
            self.rush_key = None
            self.rush_last_attack = s["frame"]
        elif self.rush_path:
            elapsed = s["frame"]-prev["frame"]
            if (elapsed>12 or a["combo"]>prev["p1"]["combo"] or b.get("hitstun",0)
                    or not (600<=move<739 or 900<=move<1200)):
                self.rush_path = self.rush_key = None
            elif s["frame"]-self.rush_last_attack>150:
                self.rush_path = self.rush_key = None
            elif (self.rush_key is None or move!=prev["p2"]["move"]
                  or mf<prev["p2"].get("move_frame",-1)):
                # Keep the rush type and the last three moves in long strings.
                self.rush_path = next_rush_path(self.rush_path,b["id"],move)
                self.rush_key = (b["id"],self.rush_path,zone(s))
                self.rush_last_attack = s["frame"]
                self.rush_contact_pending = 0<=mf<=4
                with self.db:
                    self.db.execute("""INSERT INTO rush_attacks(fighter,path,zone,move,seen)
                        VALUES(?,?,?,?,1) ON CONFLICT(fighter,path,zone) DO UPDATE SET seen=seen+1""",
                        (*self.rush_key,move))
            if self.rush_key and self.rush_contact_pending:
                block = a["blocks"]>prev["p1"]["blocks"]
                hit = a["lost"]>prev["p1"]["lost"] and a.get("hitstun",0)>0
                if block or hit:
                    self.rush_contact_pending = False
                    if 0<mf<=40:
                        n,t = self.rush_timings.get(self.rush_key,(0,mf))
                        self.rush_timings[self.rush_key] = n+1,min(t,mf)
                        with self.db:
                            self.db.execute("""UPDATE rush_attacks SET contacts=?,earliest=?
                                WHERE fighter=? AND path=? AND zone=?""",
                                (n+1,min(t,mf),*self.rush_key))
                elif self.rush_key[2]==zone(s):
                    n,t = self.rush_timings.get(self.rush_key,(0,0))
                    if n>=3:
                        s["rush_to_contact"] = max(0,t-mf-2)
        s["rush_path"] = self.rush_path

    def record_life_drop(self, s):
        a,b = s["p1"],s["p2"]
        previous = self.last
        if a["life"]>=previous["p1"]["life"] or s["frame"]<=previous["frame"]:
            return
        enemy = previous["p2"]
        with self.db:
            self.db.execute("""INSERT INTO incoming_damage_samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (self.round_id,previous["frame"],s["frame"],previous["p1"]["life"],
                             a["life"],previous["p1"]["move"],a["move"],enemy["move"],
                             enemy.get("move_frame"),b["move"],b.get("move_frame"),b.get("combo")))

    def observe(self, s):
        s["cornered"] = cornered(s)
        s["back_near_wall"] = back_near_wall(s)
        key = (s["session"], s["mode"], s["round"])
        alive = all(s[p]["life"] > 0 for p in ("p1","p2"))
        full_hp = all(s[p]["life"]==s[p]["max_life"] for p in ("p1","p2"))
        pose=round_pose_result(s) if alive else None
        if pose:
            if self.first and key==self.key and s["frame"]>=self.last["frame"] and all(
                    s[p]["id"]==self.first[p]["id"] for p in ("p1","p2")):
                self.record_life_drop(s)
                self.finish_round(s,pose)
            elif self.first:
                self.pause()
            self.ko_key = key
            self.between_rounds = True
            return
        if self.between_rounds and not self.first and key==self.ko_key and not full_hp:
            return
        reset = (self.first and key==self.key and s["mode"] in (3,4) and full_hp
                 and all(s[p]["move"]==1 for p in ("p1","p2"))
                 and any(self.last[p]["life"]<self.last[p]["max_life"] for p in ("p1","p2")))
        if reset:
            self.pause()
            self.between_rounds = True
        if self.first and (key != self.key or s["frame"] < self.last["frame"] or
                           any(s[p]["id"] != self.first[p]["id"] for p in ("p1","p2"))):
            self.pause()
        if not self.first:
            if not alive:
                self.ko_key = key
                return
            full = full_hp and (self.between_rounds or self.ko_key == (key[0], key[1], key[2]-1))
            self.between_rounds = False
            self.key, self.first, self.last = key, s, s
            with self.db:
                self.round_id = self.db.execute("INSERT INTO rounds(started,complete_start,mode,opponent) VALUES(?,?,?,?)",
                                                (time.time(), int(full), s["mode"], s["p2"]["id"])).lastrowid
            self.last_block = None
            self.edge_pattern = self.input_edge_frame = None
            self.last_bait = None
            self.di_hit_frame = None
            self.wall_impact_frame = None
            self.perfect_contact = None
            self.exhausted = self.opponent_exhausted = False
            self.block_drive_damage = 0
            self.rush_path = self.rush_key = None
            self.our_block_frame = self.approach_until = None
            self.last_walk_press = self.last_throw_tech = None
            self.last_retreat_frame = self.reversal_review = None
            self.flames = 0 if full else None
            self.fan_frame = self.cover_frame = None
            self.fan_request = self.fan_action = self.cover_kind = None
            self.fan_danger_until = s["frame"]-1
            self.saihasho_until = -1
            self.saihasho_hits = 0
            self.saihasho_od = False
            self.ingrid_projectile_until = -1
            self.dhalsim_fire_until = -1
            self.akuma_fire_until = -1
            self.guile_boom_until = -1
            self.guile_boom_tail = 0
            self.jp_ghost = None
            self.jp_spikes = ()
            self.jp_rise_frame = None
            self.mai_rise_frame = None
        a,b = s["p1"],s["p2"]
        prior = self.last["p1"]
        if b["id"]==ZANGIEF_ID:
            if (a["move"]==b["move"]==9 and back_near_wall(s) and POKE_RANGE<gap(s)<=1.43
                    and max(a["y"],b["y"])<=.12):
                # The OD grab began four ticks after both forward walks converged.
                s["zangief_approach_until"]=s["frame"]+4
            elif (self.last is not s and forward(s)==forward(self.last)
                    and self.last.get("zangief_approach_until",-1)>=s["frame"] and 0<b["move"]<17):
                s["zangief_approach_until"]=self.last["zangief_approach_until"]
        if b["id"]==MARISA_ID and self.last_retreat_frame is not None:
            s["marisa_after_retreat"]=0<=s["frame"]-self.last_retreat_frame<=15
        if self.reversal_review is not None and alive:
            self.review_drive_reversal(s)
        if b["id"] in (CAMMY_ID,BLANKA_ID,MARISA_ID,JAMIE_ID):
            if 330<=prior["move"]<=344 and (0<a["move"]<20 or b["id"]==MARISA_ID and 510<=a["move"]<=516):
                self.mai_rise_frame=s["frame"]-max(0,a.get("move_frame",0))
            s["mai_just_rose"]=(self.mai_rise_frame is not None and
                                0<=s["frame"]-self.mai_rise_frame<INPUT_DELAY)
        self.record_life_drop(s)
        if gap(s)<.001:
            # Avoid choosing the opposite guard at equal X. Only inherit a
            # side observed in this round, including across repeated samples.
            if s is self.first:
                s["overlap_forward"] = None
            else:
                s["overlap_forward"] = (forward(self.last) if gap(self.last)>=.001
                                        else self.last.get("overlap_forward"))
        # Count from the last actual forward key-down, not from a policy tick.
        s["walk_repress"] = (self.last_walk_press is not None and self.last_walk_press[0]==forward(s)
                             and s["frame"]-self.last_walk_press[1]<12)
        if (a["move"],b["move"]) in ((320,321),(321,320)):
            self.last_throw_tech=s["frame"]
        s["after_throw_tech"]=self.last_throw_tech is not None and s["frame"]-self.last_throw_tech<12
        s["known_normal"] = (b["id"],b["move"]) in NORMALS
        s["parry_lead"] = sorted(self.parry_delays)[len(self.parry_delays)//2] if len(self.parry_delays)>=4 else INPUT_DELAY
        n,earliest = self.contact_frames.get((b["id"],b["move"]),(0,0))
        count,first = self.precise_contacts.get((b["id"],b["move"]),(0,0))
        if count>=4:
            earliest = min(first,earliest) if n>=4 else first
            n = count
        if n >= 4:
            s["first_contact_frame"] = earliest
        s["frames_to_contact"] = max(0,earliest-b.get("move_frame",earliest)) if n >= 4 else 0
        previous_b = self.last["p2"]
        if b["id"]==MARISA_ID and b["move"]==5 and s is not self.first:
            s["marisa_crouch_after_retreat"]=(
                0<=s["frame"]-self.last["frame"]<=INPUT_DELAY and
                (previous_b["move"]==13 and a["move"] in (4,480,481,489) and gap(s)>=1.8
                 or previous_b["move"]==5 and self.last.get("marisa_crouch_after_retreat",False)
                 and b["move_frame"]>=previous_b["move_frame"]))
        if b["id"]==MANON_ID:
            s["manon_crouched_after_retreat"]=bool(
                s is not self.first and b["move"]==5 and 0<=s["frame"]-self.last["frame"]<=INPUT_DELAY
                and (previous_b["move"]==13 and 0<=b.get("move_frame",-1)<=INPUT_DELAY
                     or previous_b["move"]==5 and self.last.get("manon_crouched_after_retreat")
                     and b["move_frame"]>=previous_b["move_frame"]))
        if b["id"]==BLANKA_ID:
            # Keep the observation through repeated reads of the same crouch.
            s["blanka_crouch_after_knees"]=bool(
                s is not self.first and b["move"]==5 and 0<=b.get("move_frame",-1)<INPUT_DELAY
                and 0<=s["frame"]-self.last["frame"]<=INPUT_DELAY
                and (previous_b["move"]==640 or previous_b["move"]==5
                     and self.last.get("blanka_crouch_after_knees")
                     and previous_b.get("move_frame",-1)<=b["move_frame"]))
        if b["id"]==AKUMA_ID:
            move=b["move"]
            mf=b.get("move_frame",-1)
            release=AKUMA_HADOKEN.get(move)
            if release:
                active,limit=release
                if mf>=active and not b.get("hitstun",0) and (s is self.first or previous_b["move"]!=move
                        or previous_b.get("move_frame",-1)<active or mf<previous_b.get("move_frame",-1)):
                    self.akuma_fire_until=s["frame"]-mf+limit
            contact=(a["blocks"]>prior["blocks"] or a["lost"]>prior["lost"]
                     or a.get("perfect_contact") and not prior.get("perfect_contact"))
            if forward(s)!=forward(self.last) or contact and (0<move<20 or release and mf>=release[0]):
                self.akuma_fire_until=-1
            winding_up=not b.get("hitstun",0) and (move in (900,902,903) or release is not None and 0<=mf<release[0])
            s["akuma_fire_guard"]=(gap(s)>POKE_RANGE and not a["combo"]
                                  and (winding_up or s["frame"]<=self.akuma_fire_until))
        if b["id"]==GUILE_ID:
            move=b["move"]
            mf=b.get("move_frame",-1)
            casting=move in GUILE_BOOM_WINDOW
            if casting and mf>=9 and (s is self.first or previous_b["move"]!=move
                    or previous_b.get("move_frame",-1)<9 or mf<previous_b.get("move_frame",-1)):
                self.guile_boom_until=s["frame"]-mf+GUILE_BOOM_WINDOW[move]
                self.guile_boom_tail=6 if move>=956 else 0
            contact=(a["blocks"]>prior["blocks"] or a["lost"]>prior["lost"]
                     or a.get("perfect_contact") and not prior.get("perfect_contact"))
            if forward(s)!=forward(self.last):
                self.guile_boom_until=-1
            elif contact and (0<move<20 or casting and mf>=9):
                self.guile_boom_until=min(self.guile_boom_until,s["frame"]+self.guile_boom_tail)
            s["guile_boom_guard"]=(gap(s)>=1.45 and not a["combo"]
                                   and (casting and 0<=mf<9 or s["frame"]<=self.guile_boom_until
                                        and (casting or 0<move<20 or move in (918,920))))
        if b["id"]==JP_ID:
            move=b["move"]
            mf=b.get("move_frame",-1)
            if 330<=previous_b["move"]<=345 and 0<move<20:
                self.jp_rise_frame=s["frame"]-max(0,mf)
            s["jp_just_rose"]=(self.jp_rise_frame is not None and 0<=s["frame"]-self.jp_rise_frame<16)
            # Automatic Departure spikes: regular 150-159, OD 110-119 and
            # 140-149. Track from the cast, including while JP moves freely.
            if 915<=move<=920 and mf>=0 and (s is self.first or previous_b["move"]!=move
                                             or mf<previous_b.get("move_frame",-1)):
                cast_frame=s["frame"]-mf
                self.jp_spikes=tuple(cast_frame+delay for delay in ((150,) if move<=917 else (110,140)))
            if (b["lost"]>previous_b["lost"] or b.get("hitstun",0)>0 or move in (936,937,939,940,947,948)):
                self.jp_spikes=()
            self.jp_spikes=tuple(f for f in self.jp_spikes if s["frame"]<f+10)
            if self.jp_spikes:
                s["jp_spike_in"]=self.jp_spikes[0]-s["frame"]
            else:
                s.pop("jp_spike_in",None)
            if move in (975,976) and (s is self.first or previous_b["move"]!=move
                                     or mf<previous_b.get("move_frame",-1)):
                # At 4.9 units a ghost hit two ticks after JP returned to
                # neutral. Bound its lifetime using travel speed and the
                # attack window; an observed contact ends it earlier.
                self.jp_ghost=(move,s["frame"]-mf+max(54,32+math.ceil(gap(s)/.13)))
            if self.jp_ghost:
                cast,until=self.jp_ghost
                contact=(a["blocks"]>prior["blocks"] and a.get("blocked_move")==cast
                         or (move==cast or 0<move<20) and (a["lost"]>prior["lost"] or
                             a.get("perfect_contact") and not prior.get("perfect_contact")))
                interrupted=(previous_b["move"]==cast and move!=cast and
                             previous_b.get("move_frame",0)+s["frame"]-self.last["frame"]<13)
                if contact or interrupted or s["frame"]>until:
                    self.jp_ghost=None
            s["jp_ghost_pending"]=self.jp_ghost is not None
            s["jp_torbalan_guard"]=None
            if move in (972,973):
                s["jp_torbalan_guard"]=JP_TORBALAN_GUARD[move]
            elif self.jp_ghost and (move==self.jp_ghost[0] or 0<move<20):
                s["jp_torbalan_guard"]=JP_TORBALAN_GUARD[self.jp_ghost[0]]
        if b["id"]==RYU_ID and b["move"]==941:
            s["ryu_od_dp_landing"]=(previous_b["move"]==936 or
                                    previous_b["move"]==941 and self.last.get("ryu_od_dp_landing",False))
        if b["id"]==DHALSIM_ID:
            mf=b.get("move_frame",-1)
            # Light Yoga Fire (900 -> 901) hit up to 78 ticks after 901 began,
            # with Dhalsim already walking. Track a released shot across recovery.
            if (b["move"]==901 and mf>=14 and (s is self.first or previous_b["move"]!=901
                    or previous_b.get("move_frame",-1)<14 or mf<previous_b.get("move_frame",-1))):
                self.dhalsim_fire_until=s["frame"]-mf+90
            if (forward(s)!=forward(self.last) or (0<b["move"]<20 or b["move"]==901)
                    and (a["blocks"]>prior["blocks"] or a["lost"]>prior["lost"]
                         or a.get("perfect_contact") and not prior.get("perfect_contact"))):
                self.dhalsim_fire_until=-1
            s["dhalsim_fire_guard"]=(s["frame"]<=self.dhalsim_fire_until and gap(s)>=2
                                     and a["y"]<=.12 and not a["combo"]
                                     and (0<b["move"]<20 or b["move"]==901))
        if b["id"]==INGRID_ID:
            # At long range the first contact followed these casts by up to
            # 70 frames, including 22 frames after Ingrid returned to neutral.
            mf=b.get("move_frame",0)
            casting=b["move"] in (900,901,902,904)
            if casting and (s is self.first or previous_b["move"]!=b["move"]
                    or mf<previous_b.get("move_frame",0)):
                self.ingrid_projectile_until=s["frame"]-mf+76
            # A previous shot can land while Ingrid is starting the next one.
            contact=a["blocks"]>prior["blocks"] or a["lost"]>prior["lost"]
            if (forward(s)!=forward(self.last) or
                    contact and not (casting and mf<30 and gap(s)>=2)):
                self.ingrid_projectile_until=-1
            s["ingrid_projectile_guard"]=(s["frame"]<=self.ingrid_projectile_until
                                          and gap(s)>=2 and a["y"]<=.12 and not a["combo"])
        if b["id"]==JURI_ID:
            # Both projectiles keep travelling after the casting animation ends.
            mf=b.get("move_frame",0)
            release=10 if b["move"]==922 else 15
            if (b["move"] in (922,926) and mf>=release and (s is self.first
                    or previous_b["move"]!=b["move"] or previous_b.get("move_frame",0)<release
                    or previous_b.get("move_frame",0)>mf)):
                self.saihasho_od=b["move"]==922
                self.saihasho_hits=2 if self.saihasho_od else 1
                self.saihasho_until=s["frame"]+release+(120 if self.saihasho_od else 80)-mf
            if forward(s)!=forward(self.last):
                self.saihasho_hits=0
            elif self.saihasho_hits and (b["move"] in (922,926) or 0<b["move"]<20):
                contacts=max(a["blocks"]-prior["blocks"],int(a["lost"]>prior["lost"]))
                self.saihasho_hits=max(0,self.saihasho_hits-contacts)
            s["saihasho_active"]=self.saihasho_hits>0 and s["frame"]<self.saihasho_until
            s["saihasho_od"]=s["saihasho_active"] and self.saihasho_od
        # A new paired damage/trade signal during a parry, as used by SF6 Training Reactions.
        def parry_signal(player):
            return player.get("perfect_contact") is True and 480<=player["move"]<=489
        system_event = None
        if parry_signal(a) and not parry_signal(prior):
            self.perfect_contact = (s["frame"],b["move"])
            system_event = "perfect_parry"
        if self.perfect_contact and b["id"]==DHALSIM_ID:
            # The hit freeze alone can last 60 telemetry ticks. Start the
            # expiry clock on thaw while the same parried normal is frozen.
            if (b["move"]==self.perfect_contact[1] and 486<=a["move"]<=488
                    and a.get("stop",0) and previous_b["move"]==b["move"]
                    and b.get("move_frame")==previous_b.get("move_frame")):
                self.perfect_contact=(s["frame"],b["move"])
        if self.perfect_contact and b["id"]==HONDA_ID:
            seen,move=self.perfect_contact
            if move in HONDA_HEADBUTTS and b["move"]==move and 480<=a["move"]<=489 and a.get("stop",0):
                # Game ticks continue while both action animations are frozen.
                self.perfect_contact=(s["frame"],move)
            elif (previous_b["move"]==move and (move,b["move"]) in ((900,907),(901,908),(902,908))
                    and s["frame"]-seen<=60):
                # On a parried headbutt, the vulnerable landing has a new action ID.
                self.perfect_contact=(s["frame"],b["move"])
        if (self.perfect_contact and (s["frame"]-self.perfect_contact[0]>60
                or b["move"]!=self.perfect_contact[1] or a.get("hitstun",0) or a["move"]>=600)):
            self.perfect_contact=None
        s["parried_move"]=self.perfect_contact[1] if self.perfect_contact else None
        if a["move"] in (855,856,857):
            for label,states in (("di_crumple",(276,277)),("wall_splat",(284,285)),("wall_stun",(293,294))):
                if b["move"] in states and previous_b["move"] not in states:
                    system_event=label
        elif (b["move"] in (impact_start_motion(b["id"]),856,857)
                and a["move"] in (293,294) and prior["move"] not in (293,294)):
            system_event="received_wall_stun"
        if system_event:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO system_events VALUES(?,?,?,?,?)",
                    (self.round_id,s["frame"],b["id"],b["move"] if system_event=="perfect_parry" else previous_b["move"],system_event))
        self.observe_input(s,self.last)
        elapsed = s["frame"]-self.last["frame"]
        if b["id"]==BLANKA_ID and b["move"]==873 and previous_b["move"]==873 and forward(s)==forward(self.last):
            age=b.get("move_frame",-1)-previous_b.get("move_frame",-1)
            if 0<elapsed<=INPUT_DELAY and age==elapsed:
                s["blanka_roll_closing"]=max(0,(gap(self.last)-gap(s))/elapsed)
            elif elapsed==age==0 and s is not self.first:
                s["blanka_roll_closing"]=self.last.get("blanka_roll_closing",0)
        s["rush_closing"] = self.last.get("rush_closing",0) if elapsed==0 else 0
        if (0<elapsed<=3 and b["move"]==previous_b["move"] and forward(s)==forward(self.last)
                and b["move"] in RUSH_MOVES.get(b["id"],())):
            advance = (previous_b["x"]-b["x"])*(1 if forward(s)=="right" else -1)
            s["rush_closing"] = max(0,min(.13,advance/elapsed,(gap(self.last)-gap(s))/elapsed))
        self.observe_rush(s,self.last)
        # The camera cut changes Mai's DI action before HP and combo update.
        # During her remaining recovery the victim is already in crumple (276).
        di_hit = (a["move"] in (856,857) and b["move"]==276
                  or a["move"]==855 and b["lost"]-previous_b["lost"]>=100)
        if di_hit and a["combo"]>0 and b.get("hitstun",0)>0:
            self.di_hit_frame = s["frame"]
        elif 600 <= a["move"] < 650 or b.get("hitstun",0)==0 and a["move"] != 855:
            self.di_hit_frame = None
        s["di_followup"] = self.di_hit_frame is not None and s["frame"]-self.di_hit_frame <= 100
        if a["move"] in (855,856,857) and b["move"] in (284,285,286,287,293,294):
            self.wall_impact_frame=s["frame"]
        if self.wall_impact_frame is not None and (s["frame"]-self.wall_impact_frame>240
                or 600<=a["move"]<700 or 0<b["move"]<20):
            self.wall_impact_frame=None
        s["di_wall_followup"]=self.wall_impact_frame is not None
        elapsed = s["frame"] - self.last["frame"]
        if b["id"]==13 and b["move"] in (955,957,959):
            self.fan_danger_until = s["frame"]+40
        elif 0<b["move"]<17 and (b.get("input_bits",0) or 0)&~14:
            self.fan_danger_until = max(self.fan_danger_until,s["frame"]+8)
        s["fan_danger"] = s["frame"]<=self.fan_danger_until
        s["air_retreating"] = self.last.get("air_retreating",False) if elapsed==0 else False
        if b["id"] in (LUKE_ID,JAMIE_ID) and b["y"]>.12:
            s["air_advance_per_frame"]=(self.last.get("air_advance_per_frame")
                                        if elapsed==0 and forward(s)==forward(self.last) else None)
        if 0 < elapsed <= 6 and forward(s) == forward(self.last):
            advance = (previous_b["x"] - b["x"]) * (1 if forward(s) == "right" else -1)
            s["air_retreating"] = b["y"]>.12 and advance < -.008*elapsed
            if b["id"] in (LUKE_ID,JAMIE_ID) and b["y"]>.12:
                s["air_advance_per_frame"]=advance/elapsed
            if advance > 0.008 * elapsed:
                self.approach_until = s["frame"] + 4
            elif advance < 0:
                self.approach_until = None
        elif elapsed > 6 or forward(s) != forward(self.last):
            self.approach_until = None
        s["approaching"] = self.approach_until is not None and s["frame"] <= self.approach_until
        attempts = self.poke_history.get(self.poke_context(s),())
        s["poke_risk"] = (sum(attempts)>=2 and sum(attempts)*2 >= len(attempts)
                          and (self.last_bait is None or s["frame"]-self.last_bait>12))
        if b["blocks"] > previous_b["blocks"] and 600 <= a["move"] < 650:
            self.our_block_frame = s["frame"]
        if a["move"] != prior["move"]:
            if (prior["move"] in (1200,1204) and "move_frame" in prior
                    and remaining(prior)<=max(4,min(elapsed,12))
                    and a["move"] not in (1200,1204) and not a.get("hitstun",0)):
                self.flames = 5
            if a["move"] in BOOSTED_START and self.flames is not None:
                self.flames = max(0,self.flames-1)
            elif a["move"] in NORMAL_START:
                self.flames = 0
        style = a.get("flame_style")
        # A level above one corroborates a multi-stock read. Some builds expose
        # only a style toggle; retain the observed SA1 refill and special uses.
        if style in (2,3,4,5) and (self.flames is None or style != prior.get("flame_style")):
            self.flames = style
        a["flames"] = self.flames if self.flames is not None else (style if style in (0,1) else None)
        if a["move"] in FAN_MOVES:
            if prior["move"] not in FAN_MOVES or self.fan_frame is None:
                self.cover_frame = self.cover_kind = None
                self.fan_action = None
                if self.fan_request and 0<=s["frame"]-self.fan_request[1]<=16:
                    requested = self.fan_request[0]
                    if (requested in ("od_fan","double_fan")) == (a["move"] in OD_FAN_MOVES):
                        self.fan_action = requested
                self.fan_request = None
            self.fan_frame = s["frame"]
        elif (defending(s) or forward(s)!=forward(self.last) or a["move"]>=600 and a["move"] not in (760,761)):
            self.fan_action = self.fan_frame = self.cover_frame = self.cover_kind = None
        s["fan_in_flight"] = self.fan_frame is not None and s["frame"]-self.fan_frame<=45
        s["fan_action"] = self.fan_action if s["fan_in_flight"] else None
        if s["fan_in_flight"]:
            last_b = self.last["p2"]
            if b["blocks"] > last_b["blocks"] or (a["combo"] > prior["combo"] and b["lost"] > last_b["lost"]):
                if a["move"] in FAN_MOVES or a["move"] < 100:
                    self.cover_frame = s["frame"]
                    self.cover_kind = "fan_pressure" if b["blocks"]>last_b["blocks"] else "fan_hit"
        if s["p1"]["drive"] <= 0:
            self.exhausted = True
        elif s["p1"]["drive"] >= 6:
            self.exhausted = False
        s["burnout"] = self.exhausted
        confirmed_block=(b["blocks"]>previous_b["blocks"] and b.get("blocked_move")==a["move"])
        if confirmed_block and not self.opponent_exhausted:
            self.block_drive_damage+=max(0,previous_b["drive"]-b["drive"])
        s["block_drive_damage"]=self.block_drive_damage
        if b["drive"]<=0:
            if not self.opponent_exhausted and previous_b["drive"]>0:
                event="opponent_burnout"
                if confirmed_block:
                    event="opponent_burnout_on_block"
                with self.db:
                    self.db.execute("INSERT OR IGNORE INTO system_events VALUES(?,?,?,?,?)",
                                    (self.round_id,s["frame"],b["id"],b["move"],event))
            self.opponent_exhausted=True
        elif b["drive"]>=6:
            self.opponent_exhausted=False
        s["opponent_burnout"]=self.opponent_exhausted
        if a["blocks"] > prior["blocks"] or (a.get("blockstun",0) > 0 and a["blocked_move"] >= 0):
            self.last_block = (s["frame"], s["p1"]["blocked_move"])
        s["recent_block"] = (self.last_block is not None and s["frame"]-self.last_block[0]<=18
                             and self.last_block[1] == b["move"])
        self.last = s
        dealt, taken = damage(self.first, s)
        if not alive:
            result = "draw" if s["p1"]["life"] == s["p2"]["life"] == 0 else (
                "win" if s["p2"]["life"] == 0 else "loss")
            self.finish_round(s,result)
            self.ko_key = key
        elif elapsed>0 and s["frame"] % 30 == 0:
            with self.db:
                self.db.execute("UPDATE rounds SET dealt=?,taken=? WHERE id=?", (dealt,taken,self.round_id))

    def review_drive_reversal(self,s):
        exchange,frame,move,blocks,lost=self.reversal_review
        if s["frame"]-frame<60:
            return
        a=s["p1"]
        pressure=a["blocks"]>blocks or a["lost"]>lost
        if cornered(s):
            event="reversal_still_cornered"
            bonus=-.05 if pressure else 0
        else:
            event="reversal_escape_under_pressure" if pressure else "reversal_escape"
            bonus=0 if pressure else .05
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO system_events VALUES(?,?,?,?,?)",
                            (self.round_id,s["frame"],s["p2"]["id"],move,event))
            self.db.execute("UPDATE exchanges SET reward=reward+? WHERE id=? AND round_id=?",
                            (bonus,exchange,self.round_id))
        self.reversal_review=None

    def finish_round(self,s,result):
        dealt,taken=damage(self.first,s)
        with self.db:
            self.save_reads()
            self.db.execute("""UPDATE rounds SET dealt=?, taken=?, result=?,
                flawless=CASE WHEN complete_start=1 AND mode IN (3,4)
                THEN (?='win' AND ?=0) ELSE NULL END WHERE id=?""",
                            (dealt,taken,result,result,taken,self.round_id))
        self.first = self.round_id = self.last_block = None
        self.reversal_review = None

    def context(self, s):
        if throw_response(s):
            return "throw_defense",s["p2"]["move"]
        if parry_punish(s):
            return "parry_punish",s["p2"]["move"]
        if punish_action(s,s.get("recent_block",False)):
            return "punish",s["p2"]["move"]
        if startup_check(s):
            return ("input_check",s["predicted_startup"]) if s.get("predicted_startup") else ("startup_check",s["p2"]["move"])
        if take_turn(s):
            return "take_turn",s["p2"]["move"]
        if s.get("rush_path") and not s.get("di_followup"):
            return s["rush_path"],s["p2"]["move"]
        if check_approach(s) and not s.get("fan_in_flight"):
            return "approach_check",s["p2"]["move"]
        if (self.last_block and s["frame"] - self.last_block[0] <= 18
                and (s["p2"]["move"] < 600 or s["p2"]["move"] == self.last_block[1]
                     or self.last_block[0] == s["frame"])):
            return "after_block", self.last_block[1]
        if self.our_block_frame is not None and s["frame"] - self.our_block_frame <= 30 and approach_throw(s):
            return "after_our_blocked_hit", s["p2"]["move"]
        if self.cover_frame is not None and s["frame"] - self.cover_frame <= 26:
            return self.cover_kind, s["p2"]["move"]
        if s.get("fan_action") in ("held_fan","double_fan","od_fan"):
            return "fan_follow",s["p2"]["move"]
        if fan_setup(s):
            return "fan_setup",s["p2"]["move"]
        return "react", s["p2"]["move"]

    def choose(self, s, phase, move, prior):
        weights = options(s, phase)
        if self.exhausted:
            for action in (*RUSH_OPENERS,"parry","od_fan","double_fan","drive_reversal"):
                weights.pop(action,None)
        if len(weights) == 1:
            return next(iter(weights))
        a, b = s["p1"], s["p2"]
        area = zone(s)
        # Sparse contexts borrow observations of this same move at other meter levels.
        rows = self.db.execute("""SELECT action, SUM(reward*w),SUM(w) FROM (
            SELECT action,reward + CASE WHEN flawless=1 THEN 0.06 ELSE 0 END AS reward,
                (CASE WHEN drive=? AND sa=? THEN 1.0 ELSE 0.25 END) *
                (CASE WHEN json_extract(before_json,'$.cornered') != ? THEN 0.35 ELSE 1.0 END) *
                (CASE WHEN (json_extract(before_json,'$.p1.flames')>0) != ? THEN 0.5 ELSE 1.0 END) *
                (CASE WHEN (json_extract(before_json,'$.p2.move_frame')<=8) != ? THEN 0.4 ELSE 1.0 END) *
                (CASE WHEN (json_extract(before_json,'$.p2.drive')<1)=?
                        AND CAST(json_extract(before_json,'$.p2.sa') AS INTEGER)=?
                        AND (json_extract(before_json,'$.p1.hp')<0.3)=?
                      THEN 1.0 ELSE 0.5 END) AS w
            FROM exchanges JOIN rounds ON rounds.id=round_id
            WHERE fighter=? AND move=? AND zone=? AND phase=?
            ORDER BY exchanges.id DESC LIMIT 600) GROUP BY action""",
            (int(a["drive"]),int(a["sa"]),cornered(s),None if a.get("flames") is None else a["flames"]>0,
             b.get("move_frame",0)<=8,b["drive"]<1,int(b["sa"]),a["hp"]<0.3,
             b["id"],move,area,phase))
        scores = {action:(total,count) for action,total,count in rows}
        if phase.startswith("rush_"):
            for action in weights:
                old,n = self.previous_rush_scores.get((b["id"],phase,move,area,action),(0,0))
                total,count = scores.get(action,(0,0))
                scores[action] = total+old*.5,count+n*.5
        if phase == "react":
            for action,total,count in self.db.execute("""SELECT action,SUM(score),COUNT(*) FROM (
                SELECT action,score FROM defense_observations WHERE fighter=? AND move=? AND zone=?
                ORDER BY exchange_id DESC LIMIT 300) GROUP BY action""",(b["id"],move,area)):
                base,n = scores.get(action,(0,0))
                scores[action] = base + total*0.5, n + count*0.5
        experience = sum(scores.get(action,(0,0))[1] for action in weights)
        exploration = max(0.02, 0.12 / math.sqrt(1 + experience/15))
        if random.random() < exploration:
            return random.choice(list(weights))
        sensitivity = min(32, 7 + experience / 8)
        for action in weights:
            legacy = prior.get(area, {}).get(action, {}).get("value", 0)
            total,count = scores.get(action,(0,0))
            weights[action] *= math.exp(sensitivity * max(-0.8,min(0.65,(total+2*legacy)/(count+2))))
        recent = self.recent_rush_openers.get(b["id"])
        if recent and "rush" in weights:
            mixed = {key:weights[key]/(1+recent.count(key)) for key in RUSH_OPENERS if key in weights}
            scale = sum(weights[key] for key in mixed)/sum(mixed.values())
            weights.update({key:value*scale for key,value in mixed.items()})
        return random.choices(list(weights), weights=list(weights.values()))[0]

    def record(self, rid, start, end, action, phase, move, events, route=None, sa3_input=False,throw_input=False):
        dealt, taken = damage(start, end)
        if route is not None:
            if action in RUSH_OPENERS:
                route.rush_started = any(e[1]==760 for e in events)
                if route.rush_started and route.pressed is not None:
                    self.recent_rush_openers.setdefault(start["p2"]["id"],deque(maxlen=3)).append(action)
            route.outcome = route.classify(events)
        if action == "intercept" and route is not None:
            self.learn_poke(start,route.outcome,taken)
        if action == "bait_guard":
            self.last_bait = end["frame"]
        self.learn_contact(start,events)
        if action in ("timed_parry","timed_parry_low"):
            self.learn_parry_delay(start,events)
        a, b = start["p1"],start["p2"]
        blocked = end["p1"]["blocks"]-a["blocks"]
        if blocked:
            self.learn_block_frames(b["id"],events)
        was_blocked = end["p2"]["blocks"]-b["blocks"]
        drive = max(0, a["drive"] - min(row[3] for row in events))
        sa = max(0, a["sa"] - min(row[4] for row in events))
        reward = (dealt/b["max_life"] - 3*taken/a["max_life"] - 0.06*(taken>0)
                  + 0.025*(blocked>0 and taken==0))
        if was_blocked>0 and taken==0 and drive_pressure(start):
            drain=end.get("block_drive_damage",0)-start.get("block_drive_damage",0)
            reward += .04 * min(1,max(0,drain))
        if route is None or route.confirmed is None:
            reward -= 0.009*drive + 0.025*sa
        if action=="walk" or action in RUSH_OPENERS:
            reward += 0.012 * min(1,max(0,gap(start)-gap(end)))
        review_reversal=(action=="drive_reversal" and b["id"]==MARISA_ID and cornered(start)
                         and drive>0 and dealt>0 and not taken and any(e[1]==851 for e in events))
        if not review_reversal and cornered(start) and not cornered(end) and taken == 0 and end["p1"]["life"] > 0:
            reward += 0.05
        with self.db:
            self.save_reads()
            inserted = self.db.execute("""INSERT INTO exchanges(round_id,fighter,move,zone,phase,drive,sa,action,
                dealt,taken,blocked,was_blocked,drive_spent,sa_spent,reward,before_json,after_json,events_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid,b["id"],move,zone(start),phase,int(a["drive"]),int(a["sa"]),action,dealt,taken,
                 blocked,was_blocked,drive,sa,reward,json.dumps(start),json.dumps(end),json.dumps(events)))
            if route is not None:
                if route.branch=="drive_tc":
                    self.learn_rush_damage(b["id"],start,events)
                self.db.execute("INSERT INTO combo_routes VALUES(?,?,?,?)",
                                (inserted.lastrowid,route.outcome,route.peak,route.hit_damage))
                if route.recipe:
                    extra=max(0,route.hit_damage-route.opener_damage)
                    clipped=end["p2"]["life"]==0 or end["p2"]["life"]>start["p2"]["life"]
                    self.db.execute("INSERT INTO recipe_attempts VALUES(?,?,?,?,?)",
                                    (inserted.lastrowid,route.recipe_context,route.recipe,extra,int(clipped)))
                    self.remember_recipe(route.recipe_context,route.recipe,extra,clipped)
                if (route.confirmed is not None and action in GROUND_STARTERS) or action in RUSH_OPENERS:
                    context = self.conversion_context(start,action,phase)
                    # A KO clips measured damage at remaining HP. Compare routes
                    # only when the target started with enough life for either ender.
                    comparable = route.comparable and b["life"] >= (6000 if a["sa"]>=3 else 3500)
                    self.db.execute("INSERT INTO conversion_routes VALUES(?,?,?,?,?)",
                                    (inserted.lastrowid,context,route.branch,comparable,route.rush_started))
            if sa3_input:
                self.db.execute("INSERT INTO sa3_attempts VALUES(?,?)",
                                (inserted.lastrowid,int(sa3_started(events))))
            if action in THROW_ACTIONS or action=="rush_throw":
                self.db.execute("INSERT INTO throw_results VALUES(?,?)",
                                (inserted.lastrowid,throw_result(events,throw_input,b["id"])))
            elif action in ("break_throw","jump_grab"):
                self.db.execute("INSERT INTO throw_results VALUES(?,?)",
                                (inserted.lastrowid,throw_defense_result(action,events,b["id"])))
            # Retain attacks that started after Mai had already chosen a defense.
            if action in ("guard","stand_guard","jump_back","retreat","tech","parry"):
                exposed = {}
                for previous,current in zip(events,events[1:]):
                    enemy_move = previous[2]
                    if enemy_move == move or current[0] <= previous[0]:
                        continue
                    amounts = exposed.setdefault(enemy_move,[0,0])
                    amounts[0] += max(0, previous[5] - current[5])
                    amounts[1] += max(0, current[7] - previous[7])
                for enemy_move,(hurt,guards) in exposed.items():
                    score = -3*hurt/a["max_life"] - 0.06*(hurt>0) + 0.025*(guards>0 and hurt==0)
                    self.db.execute("INSERT INTO defense_observations VALUES(?,?,?,?,?,?,?,?)",
                                    (inserted.lastrowid,b["id"],enemy_move,zone(start),action,hurt,guards,score))
            if self.round_id == rid:
                if review_reversal:
                    self.reversal_review=(inserted.lastrowid,end["frame"],move,end["p1"]["blocks"],end["p1"]["lost"])
                self.db.execute("UPDATE rounds SET dealt=?,taken=? WHERE id=?",
                                (*damage(self.first,end),rid))
        return dealt,taken


def report(path, fighter=None, move=None):
    if not path.exists():
        print("尚無逐招訓練紀錄。")
        return
    db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
    try:
        dealt,taken,full,perfect = db.execute("""SELECT COALESCE(SUM(dealt),0),COALESCE(SUM(taken),0),
            COUNT(flawless),COALESCE(SUM(flawless),0) FROM rounds
            WHERE (? IS NULL OR opponent=?)""",(fighter,fighter)).fetchone()
        matchup = "全部對手" if fighter is None else fighter_label(fighter)
        print(f"Mai 對 {matchup}：累積打出 {dealt} HP，吃傷 {taken} HP。完整本機回合 {full}，無傷勝場 {perfect}。")
        fan_labels = {"fan":"普通扇","held_fan":"蓄力扇","od_fan":"OD 扇","double_fan":"蓄力 OD 雙扇"}
        for action,n in db.execute("""SELECT action,COUNT(*) FROM exchanges
                WHERE json_extract(before_json,'$.p1.drive')>0 AND NOT COALESCE(json_extract(before_json,'$.burnout'),0)
                AND drive_spent>=json_extract(before_json,'$.p1.drive')
                AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action ORDER BY COUNT(*) DESC""",
                (fighter,fighter,move,move)):
            print(f"鬥氣在 {action} 期間降到零 {n} 次。")
        n,hits,hurt = db.execute("""SELECT COUNT(*),COALESCE(SUM(dealt>0),0),COALESCE(SUM(taken),0)
                FROM exchanges WHERE action='anti_air' AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",
                (fighter,fighter,move,move)).fetchone()
        print(f"對空嘗試 {n} 次，期間對手扣血 {hits} 次，舞吃傷 {hurt} HP。")
        for action,n,observed in db.execute("""SELECT action,COUNT(*),SUM(EXISTS (
                SELECT 1 FROM json_each(exchanges.events_json) AS event
                WHERE json_extract(event.value,'$[1]') IN (900,901,902,903,904,905,906,907,908,950,951,952,953,954,955,956,957,958)
                AND (json_extract(event.value,'$[1]') IN (906,907,908,956,957,958)) = (action IN ('od_fan','double_fan'))))
                FROM exchanges WHERE action IN ('fan','held_fan','od_fan','double_fan')
                AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action""",
                (fighter,fighter,move,move)):
            print(f"{fan_labels[action]}嘗試 {n} 次，觀測到對應普通或 OD 扇動作 {observed} 次。")
        for phase,action,n,dealt_hp,taken_hp in db.execute("""SELECT phase,action,COUNT(*),SUM(dealt),SUM(taken)
                FROM exchanges WHERE phase IN ('fan_hit','fan_pressure','fan_follow')
                AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY phase,action""",
                (fighter,fighter,move,move)):
            label = {"fan_hit":"扇子命中後","fan_pressure":"扇子被擋後","fan_follow":"出扇後接近"}[phase]
            print(f"{label}選擇 {action} 共 {n} 次，期間打出 {dealt_hp} HP，吃傷 {taken_hp} HP。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='sa3_attempts'").fetchone():
            n,active = db.execute("""SELECT COUNT(*),COALESCE(SUM(activated),0) FROM sa3_attempts
                    JOIN exchanges ON exchanges.id=exchange_id WHERE (? IS NULL OR fighter=?)
                    AND (? IS NULL OR move=?)""",(fighter,fighter,move,move)).fetchone()
            print(f"SA3 輸入 {n} 次，遊戲確認發動 {active} 次。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='throw_results'").fetchone():
            for defense,outcome,n in db.execute("""SELECT action IN ('break_throw','jump_grab') AS defense,
                    outcome,COUNT(*) FROM throw_results JOIN exchanges
                    ON exchanges.id=exchange_id WHERE (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)
                    GROUP BY defense,outcome""",(fighter,fighter,move,move)):
                label = "防摔" if defense else "主動投技"
                print(f"{label}：{outcome} {n} 次。")
            for action,n,escapes,hurt in db.execute("""SELECT action,COUNT(*),
                    SUM(json_extract(after_json,'$.cornered')=0),SUM(taken) FROM exchanges
                    WHERE json_extract(before_json,'$.cornered')=1
                    AND action IN ('back_throw','walk_throw','walk_under','corner_advance','drive_reversal')
                    AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action""",
                    (fighter,fighter,move,move)):
                print(f"牆角 {action}：{n} 次，結束時已離開牆角 {escapes or 0} 次，吃傷 {hurt} HP。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='combo_routes'").fetchone():
            for group,result in combo_bests(db,fighter,move).items():
                hp,hits,eid,rid,action,_=result
                label={"no_bar":"起手不足一格且全程未用 SA","no_SA":"全程未用 SA"}.get(group,group)
                print(f"{label} 已確認最高 {hp} HP，{hits} 段，回合 {rid}、交手 {eid}，起手 {action}。")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='system_events'").fetchone():
                names={"perfect_parry":"精準招架訊號","di_crumple":"DI 崩地","wall_splat":"DI 撞牆",
                       "wall_stun":"對手力竭撞暈","received_wall_stun":"舞力竭撞暈",
                       "opponent_burnout_on_block":"對手擋下舞的攻擊時力竭","opponent_burnout":"對手其他鬥氣歸零"}
                names.update(reversal_escape="D反後脫離版邊壓制",reversal_escape_under_pressure="D反後離牆但再受壓",
                             reversal_still_cornered="D反後仍在版邊")
                for event,n in db.execute("""SELECT event,COUNT(*) FROM system_events
                        WHERE (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY event""",
                        (fighter,fighter,move,move)):
                    print(f"{names.get(event,event)} {n} 次。")
            for action,n,dealt,taken in db.execute("""SELECT action,COUNT(*),SUM(dealt),SUM(taken) FROM exchanges
                    WHERE action IN ('raw_di','counter_di','impact_sa1','impact_sa2','timed_parry','timed_parry_low')
                    AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action""",(fighter,fighter,move,move)):
                if action=="counter_di":
                    attempts=db.execute("""SELECT events_json FROM exchanges WHERE action='counter_di'
                        AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",(fighter,fighter,move,move))
                    observed=sum(any(e[1]==855 for e in json.loads(raw)) for raw, in attempts)
                    print(f"反 DI 輸入 {n} 次，觀測到舞進入 DI 起手 {observed} 次，期間打出 {dealt} HP、吃傷 {taken} HP。")
                else:
                    print(f"{action} 出手 {n} 次，期間打出 {dealt} HP、吃傷 {taken} HP。")
            branches = (("drive_tc","綠衝取消接星孔雀第二擊",(644,)),
                        ("raw_rush_tc","裸綠衝接星孔雀第二擊",(644,)),("raw_rush_overhead","裸綠衝中段",(651,)),
                        ("heavy_ryu","重拳接重龍炎舞",(1027,1033)),("od_juggle","OD 龍炎舞",(1028,1034)))
            has_routes = db.execute("SELECT 1 FROM sqlite_master WHERE name='conversion_routes'").fetchone()
            for branch,label,moves in (branches if has_routes else ()):
                tries=started=hits=0
                for raw, in db.execute("""SELECT events_json FROM exchanges JOIN conversion_routes ON exchange_id=id
                        WHERE branch=? AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",
                        (branch,fighter,fighter,move,move)):
                    events=json.loads(raw)
                    tries+=1
                    started+=any(e[1] in moves for e in events)
                    hits+=hit_during(events,moves)
                if tries:
                    print(f"{label}選用 {tries} 次，觀測到指定招式 {started} 次，該招命中 {hits} 次。")
            for action,label,motions in (("impact_sa1","SA1",(1200,1204)),("impact_sa2","SA2",(1219,1225))):
                attempts=hits=0
                for opponent,raw in db.execute("""SELECT fighter,events_json FROM exchanges WHERE action=?
                        AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",(action,fighter,fighter,move,move)):
                    attempts+=1
                    hits+=hit_during(json.loads(raw),motions,impact_start_motion(opponent))
                if attempts:
                    print(f"{label} 破 DI 嘗試 {attempts} 次，觀測到 {label} 在對手 DI 動作中命中 {hits} 次。")
            for trigger,label in (("input_check","輸入辨識"),("startup_check","招式起手")):
                n = hits = cuts = verifiable = 0
                for opponent,enemy,peak,raw in db.execute("""SELECT fighter,move,max_hits,events_json FROM exchanges
                        JOIN combo_routes ON exchange_id=id WHERE phase=? AND (? IS NULL OR fighter=?)
                        AND (? IS NULL OR move=?)""",(trigger,fighter,fighter,move,move)):
                    n+=1
                    hits+=peak>0
                    if (opponent,enemy) in NORMALS or opponent==13 and enemy in AKI_STARTUP:
                        verifiable+=1
                        cuts+=startup_interrupted(enemy,json.loads(raw),fighter=opponent)
                print(f"{label}截擊出手 {n} 次，確認命中 {hits} 次。有起手幀表可核對的 {verifiable} 次中，觀測到打斷起手 {cuts} 次。")
            reasons = {"no_starter":"未觀測到預定起手","starter_no_contact":"起手發動，未確認接觸",
                       "opponent_throw":"確認命中前對方出投","opponent_jump":"確認命中前對方起跳",
                       "rush_no_dash":"未觀測到綠衝發動","rush_no_attack":"綠衝發動，未送起手",
                       "followup_blocked":"起手命中，追擊被擋","followup_interrupted":"起手命中，追擊被打斷"}
            for action,outcome,n in db.execute("""SELECT action,outcome,COUNT(*) FROM combo_routes
                    JOIN exchanges ON id=exchange_id WHERE (? IS NULL OR fighter=?)
                    AND (? IS NULL OR move=?) GROUP BY action,outcome""",(fighter,fighter,move,move)):
                if outcome in reasons:
                    print(f"{action}：{reasons[outcome]} {n} 次。")
            casts = refills = enhanced = 0
            for (raw,) in db.execute("""SELECT events_json FROM exchanges WHERE
                    (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",(fighter,fighter,move,move)):
                events = json.loads(raw)
                moves = {e[1] for e in events}
                casts += bool(moves & {1200,1204})
                enhanced += bool(moves & BOOSTED_START)
                refills += any(len(e)>10 and len(f)>10 and e[10] is not None and e[10]<5
                               and f[10]==5 for e,f in zip(events,events[1:]))
            print(f"逐次交手紀錄中，{casts} 筆觀測到 SA1，{refills} 筆焰回到五個，{enhanced} 筆出現強化招式。")
            attempts,hits = db.execute("""SELECT COUNT(*),COALESCE(SUM(max_hits>0),0)
                FROM combo_routes JOIN exchanges ON exchanges.id=exchange_id WHERE phase='punish'
                AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",
                (fighter,fighter,move,move)).fetchone()
            print(f"收招反擊連段嘗試 {attempts} 次，確認起手命中 {hits} 次。")
            n,linked,hp = db.execute("""SELECT COUNT(*),COALESCE(SUM(max_hits>0),0),
                COALESCE(MAX(confirmed_damage),0) FROM combo_routes JOIN exchanges ON exchanges.id=exchange_id
                WHERE phase='punish' AND json_extract(before_json,'$.di_followup')=1
                AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",(fighter,fighter,move,move)).fetchone()
            print(f"反 DI 後嘗試追打 {n} 次，確認接上 {linked} 次，最高追加 {hp} HP。")
            for action,attempts,confirmed,hits,hp in db.execute("""SELECT action,COUNT(*),
                    SUM(max_hits>0),MAX(max_hits),MAX(confirmed_damage) FROM combo_routes
                    JOIN exchanges ON exchanges.id=exchange_id WHERE (? IS NULL OR fighter=?)
                    AND (? IS NULL OR move=?) GROUP BY action""",(fighter,fighter,move,move)):
                print(f"{action} 嘗試 {attempts} 次，確認命中 {confirmed} 次，最高 {hits} 段，最高連段傷害 {hp} HP。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='recipe_attempts'").fetchone():
            for recipe,n,valid,added,avg in db.execute("""SELECT recipe,COUNT(*),SUM(clipped=0),
                    SUM(extra_damage>0),ROUND(AVG(CASE WHEN clipped=0 THEN extra_damage END))
                    FROM recipe_attempts JOIN exchanges ON id=exchange_id
                    WHERE (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY recipe""",
                    (fighter,fighter,move,move)):
                print(f"{recipe} 起手後嘗試 {n} 次，有追加傷害 {added} 次，可比較 {valid} 次，"
                      f"平均追加 {int(avg) if avg is not None else '—'} HP。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversion_routes'").fetchone():
            for phase,branch,n,hits,rush,avg,hp in db.execute("""SELECT phase,branch,COUNT(*),SUM(max_hits>0),SUM(rush_started),
                    ROUND(AVG(confirmed_damage)),MAX(confirmed_damage) FROM conversion_routes
                    JOIN combo_routes USING(exchange_id) JOIN exchanges ON exchanges.id=exchange_id
                    WHERE (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY phase,branch""",
                    (fighter,fighter,move,move)):
                label = {"drive":"嘗試綠衝取消","raw_rush":"綠衝後重攻擊","raw_rush_low":"綠衝蹲中攻擊",
                         "drive_tc":"綠衝取消接星孔雀 TC","raw_rush_tc":"裸綠衝接星孔雀 TC","heavy_ryu":"重拳取消重龍炎舞",
                         "raw_rush_overhead":"綠衝中段",
                         "raw_rush_throw":"綠衝投","od":"嘗試 OD 龍炎舞",
                         "od_juggle":"OD 龍炎舞追擊","shinobi_sa3":"忍蜂接 SA3","stock_medium":"強化中龍炎舞追擊",
                         "sa1":"嘗試 SA1","sa2":"嘗試 SA2","sa3":"嘗試 SA3"}.get(branch,"短連段")
                print(f"{phase} {label}：紀錄 {n} 次，起手命中 {hits} 次，確認綠衝 {rush} 次，平均 {avg:.0f} HP，最高 {hp} HP。")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='rush_attacks'").fetchone():
            for path,phase,n,hits,dealt,hurt in db.execute("""SELECT
                    CASE WHEN json_extract(before_json,'$.rush_path') LIKE 'rush_raw%' THEN '裸綠衝' ELSE '取消綠衝' END,
                    phase,COUNT(*),SUM(max_hits>0),SUM(dealt),SUM(taken)
                    FROM exchanges JOIN combo_routes ON exchange_id=id
                    WHERE json_extract(before_json,'$.rush_path') IS NOT NULL
                    AND action IN ('quick_punish','interrupt_jab','intercept','medium','heavy','light')
                    AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY 1,2""",(fighter,fighter,move,move)):
                print(f"對手{path}，{phase} 出手 {n} 次、確認起手命中 {hits} 次，打出 {dealt} HP、吃傷 {hurt} HP。")
            for action,outcome,n,hp,hurt in db.execute("""SELECT action,outcome,COUNT(*),SUM(dealt),SUM(taken)
                    FROM exchanges JOIN combo_routes ON exchange_id=id WHERE action IN ('rush','rush_low','rush_throw','rush_overhead')
                    AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action,outcome""",
                    (fighter,fighter,move,move)):
                name = {"rush":"後重攻擊","rush_low":"蹲中攻擊","rush_throw":"投","rush_overhead":"中段"}[action]
                print(f"舞主動綠衝接{name}，{outcome} {n} 次，打出 {hp} HP、吃傷 {hurt} HP。")
            for opponent,path,area,seen,contacts,first in db.execute("""SELECT fighter,path,zone,seen,
                    contacts,earliest FROM rush_attacks WHERE (? IS NULL OR fighter=?)
                    AND (? IS NULL OR move=?) ORDER BY seen DESC LIMIT 20""",(fighter,fighter,move,move)):
                print(f"{fighter_label(opponent)} {path} {area}：遇到 {seen} 次，確認接觸 {contacts} 次，最早接觸幀 {first or '—'}。")
            for path,action,n,dealt,hurt in db.execute("""SELECT phase,action,COUNT(*),AVG(dealt),AVG(taken)
                    FROM exchanges WHERE phase GLOB 'rush_*' AND (? IS NULL OR fighter=?)
                    AND (? IS NULL OR move=?) GROUP BY phase,action ORDER BY COUNT(*) DESC LIMIT 20""",
                    (fighter,fighter,move,move)):
                print(f"綠衝對策 {path} {action}：{n} 次，平均打出 {dealt:.0f} HP，吃傷 {hurt:.0f} HP。")
        print("角色  招式  距離  時機  回應  次數  平均打出HP  平均吃傷HP  擋住次數")
        rows = db.execute("""SELECT fighter,move,zone,phase,action,COUNT(*),ROUND(AVG(dealt),1),
            ROUND(AVG(taken),1),SUM(blocked) FROM exchanges WHERE (? IS NULL OR fighter=?)
            AND (? IS NULL OR move=?) GROUP BY fighter,move,zone,phase,action
            ORDER BY COUNT(*) DESC, AVG(reward) DESC LIMIT 40""",(fighter,fighter,move,move))
        for row in rows:
            print(fighter_label(row[0]), *row[1:],sep="  ")
        if move is not None:
            for opponent,action,n,hurt,blocks in db.execute("""SELECT fighter,action,COUNT(*),ROUND(AVG(taken),1),SUM(blocks)
                FROM defense_observations WHERE move=? AND (? IS NULL OR fighter=?)
                GROUP BY fighter,action ORDER BY AVG(taken),COUNT(*) DESC""",(move,fighter,fighter)):
                print(f"防守中遇到 {fighter_label(opponent)} 此招：{action}，{n} 次，平均吃傷 {hurt} HP，擋住 {blocks} 次。")
    finally:
        db.close()
