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
CHUN_LI_ID = 4
INGRID_ID = 32
HONDA_ID = 20
ZANGIEF_ID = 6
JURI_ID = 16
JURI_THROW_REACH = 1.02  # Separation between player origins at observed throw startups.
SPD_START = (930,935,940,945)
OICHO_START = (983,998)  # Light and OD startups observed in offline matches.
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


def combo_funded(s,cost,finishes=False,*,opener_cost=0):
    drive=s["p1"]["drive"]
    reserve=1 if cost==3 else .5
    if back_near_wall(s):
        reserve=2
    return not s.get("burnout") and (drive>=opener_cost+cost+reserve or finishes and drive>0)


ASSIST_START = {"light": 620, "medium": 616, "heavy": 605, "install": 616, "interrupt_jab": 620,
                "quick_punish":613}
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
GROUND_STARTERS = {"intercept","interrupt_jab","quick_punish","light","medium","heavy","rush_low"}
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


def recovery_guard(s):
    a,b = s["p1"],s["p2"]
    back = "left" if forward(s) == "right" else "right"
    return (back,) if b["y"] > 0.15 or (b["id"],b["move"])==(13,667) or mai_strike_guard(s)=="stand_guard" else (back,"down")


def mai_strike_guard(s):
    a,b=s["p1"],s["p2"]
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
    # A rush follow-up keeps moving into range during startup. If we guard,
    # select the stance from the current attack even before it reaches us.
    path = s.get("rush_path") or ""
    normal=NORMALS.get((b["id"],b["move"]))
    frame=b.get("move_frame",-1)
    rush_strike = path.endswith("/"+str(b["move"]))
    if (rush_strike and normal and 0<=frame<normal.startup+normal.active-1
            and normal.guard in ("low","overhead")):
        return "guard" if normal.guard=="low" else "stand_guard"
    if b["id"] not in (MAI_ID,JURI_ID,CHUN_LI_ID,INGRID_ID):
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
            or b["id"]==CHUN_LI_ID and b["move"]==608):
        return "guard"
    if normal.guard not in ("low","overhead"):
        return None
    return "guard" if normal.guard=="low" else "stand_guard"


def connected_normal_throw(mai_move,enemy_move,fighter):
    pair = (mai_move,enemy_move)
    return (pair in ((721,720),(725,724),(731,730))
            or fighter in (MAI_ID,CHUN_LI_ID) and pair==(726,725))


def throw_window(s):
    a,b = s["p1"],s["p2"]
    frame = b.get("move_frame", -1)
    if a["y"] > 0.12 or not 0 <= frame <= 8:
        return False
    # Chun-Li's caught throws started up to 0.962 units away in the match log.
    reach={JURI_ID:JURI_THROW_REACH,13:1.02,MAI_ID:1.02,CHUN_LI_ID:.97}.get(b["id"],.8)
    if b["move"] in (715,717) and frame<=7 and gap(s)<=reach:
        if (b["id"]==MAI_ID and a["move"]==341 and 0<remaining(a)<=3
                and 0<=a.get("throw_invuln",0)<=4-frame and not a.get("hitstun",0)):
            return True
        throw_invuln=a.get("throw_invuln",0)
        vulnerable=not throw_invuln or (b["id"]==JURI_ID and 0<throw_invuln<=4-frame)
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


def throw_response(s):
    if throw_window(s):
        return "break_throw"
    a,b = s["p1"],s["p2"]
    frame=b.get("move_frame",-1)
    observed_frame=frame+s.get("read_lag_frames",0)
    spd=(b["id"]==ZANGIEF_ID and b["move"] in SPD_START and gap(s)<=SPD_BUFFER and observed_frame<=3)
    oicho=(b["id"]==HONDA_ID and b["move"] in OICHO_START and gap(s)<=1.45
           and observed_frame+INPUT_DELAY<=5)
    if (frame>=0 and (spd or oicho)
            and (a["move"]<200 or 500<=a["move"]<520) and max(a["y"],b["y"])<=.12
            and not a.get("hitstun",0) and a.get("blockstun",0)<=2
            and not a.get("stop",0) and not b.get("hitstun",0)):
        return "jump_grab"
    if ((b["id"],b["move"])==(13,1000) and 0<=b.get("move_frame",-1)<26
            and gap(s)<=1.82 and not locked(s) and a["y"]<=0.12
            and not a.get("hitstun",0) and a.get("blockstun",0)<=3
            and not (480<=a["move"]<490 and remaining(a)>3)):
        return "jump_grab"
    return None


def ground_threat(s,phase):
    b = s["p2"]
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
    return (gap(s)<=2.4 and b["y"]<=.15 and not b.get("hitstun",0)
            and (32<=b["move"]<=36 or 0<b["move"]<17 and (b.get("input_bits",0) or 0)&1))


def anti_air_window(s):
    a,b = s["p1"],s["p2"]
    distance = gap(s)
    return (jump_threat(s) and not locked(s) and not defending(s) and not a.get("blockstun",0)
            and not a.get("stop",0) and not b.get("stop",0) and not b.get("full_invuln",0)
            and not (480<=a["move"]<490 and remaining(a)>3) and not can_walk_under(s)
            and .45<=distance<=1.45 and b["y"]>=.65 and not s.get("air_retreating")
            and (32<=b["move"]<=42 or 650<=b["move"]<=659 and 0<=b.get("move_frame",-1)<=5))


def safe_punish(s,phase):
    b = s["p2"]
    if b["id"]==13 and b["move"] in AKI_RECOVERY:
        return bool(punish_action(s,s.get("recent_block",False)))
    # A late normal with a long remaining recovery is a whiff-punish candidate.
    return (remaining(b) >= 15 and b.get("move_frame",0) >= 12 and not b.get("stop",0)
            and (phase == "after_block" and b["move"] == s["p1"].get("blocked_move") and remaining(b) <= 25
                 or 600 <= b["move"] < 650 and b["move_frame"] >= 18))


def impact_response(s):
    a,b = s["p1"],s["p2"]
    if (b["move"] != 855 or not 0 <= b.get("move_frame",-1) <= 23 or b["y"] > 0.12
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
    if stun>2:
        return None
    # A normal that just made contact can cancel into DI even during hitstop.
    cancel = a["move"] in (601,605,613,614,615,616,623) and a.get("stop",0)>0
    if (locked(s) and not cancel) or (480 <= a["move"] < 490 and remaining(a)>3):
        return None
    if can_spend(s,1):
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
                 or b["move"]==855 and b.get("move_frame",0)>=30))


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
    normal = 600 <= b["move"] < 650
    blocked = after_block and b["move"] == a.get("blocked_move")
    data = AKI_RECOVERY.get(b["move"]) if b["id"]==13 else None
    known = NORMALS.get((b["id"],b["move"])) if s.get("known_normal") else None
    if known and not data:
        data = (known.startup+known.active-1,-known.on_block)
    delay = max(a.get("blockstun",0),remaining(a) if a["move"]>=600 else 0)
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
                   or b["id"]==ZANGIEF_ID and b["move"] in SPD_START and frame>=8)
    impact_whiff = b["move"] == 855 and frame >= 30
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
    if b["id"]==13 and b["move"] in AKI_RECOVERY:
        return punish_action(s,s.get("recent_block",False))=="medium"
    return (CLOSE < gap(s) <= 0.9 and b["y"] <= 0.15 and b["move"] >= 600
            and b["move"] == s["p1"].get("blocked_move") and not b.get("stop",0)
            and b.get("move_frame",0) >= 12 and 10 <= remaining(b) <= 22)


def back_near_wall(s,threshold=WALL_NEAR-1):
    x, enemy = s["p1"]["x"], s["p2"]["x"]
    return (x <= -threshold and x < enemy) or (x >= threshold and x > enemy)


def cornered(s):
    return back_near_wall(s,WALL_NEAR)


def throw_open(s,from_rush=False):
    a,b = s["p1"],s["p2"]
    parry = b["id"]==13 and b["move"] in (480,489)
    dash = from_rush and a["move"]==760 and a.get("move_frame",0)>=8
    return (gap(s) <= THROW_REACH and not defending(s) and (dash or not locked(s)) and not a["combo"]
            and not s.get("rush_path") and not s.get("pending_input")
            and not a.get("stop",0) and not a.get("blockstun",0) and not 200<=a["move"]<400
            and a["y"] <= 0.12 and b["y"] <= 0.12
            and b.get("throw_invuln",0) == 0 and b.get("hitstun",0) == 0
            and not b.get("stop",0) and b.get("blockstun",0) == 0
            and (parry or 0 < b["move"] < 17 or 120 <= b["move"] < 190))


def approach_throw(s):
    a,b = s["p1"],s["p2"]
    parry = b["id"]==13 and b["move"] in (480,489) and remaining(b)>=10
    waking = 340<=b["move"]<=342 and 1<=remaining(b)<=18
    reach = 1.38 if waking or parry or 120<=b["move"]<190 else 1.16 if cornered(s) else 1.05
    return (gap(s) <= reach and not defending(s) and not locked(s) and b["y"] <= 0.12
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
        # Before we reach the wall, stop outside Gief's observed grab range.
        stop_at = SPD_BUFFER if b["id"]==ZANGIEF_ID and not cornered(s) else 1.43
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
    if (not (cornered(s) or b["id"]==ZANGIEF_ID) or not 0<b["move"]<17 or not 0<a["move"]<200
            or a["combo"] or max(a["y"],b["y"])>.12 or defending(s)
            or any(a.get(k,0) or b.get(k,0) for k in ("stop","hitstun","blockstun","full_invuln"))
            or s.get("rush_path") or s.get("pending_input") or s.get("poke_risk")
            or (b.get("input_bits") or 0)&~14 or s.get("read_lag_frames",0)>2):
        return None
    if not s.get("approaching") and not (cornered(s) and b.get("move_frame",0)>=4):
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
    if b["id"]==HONDA_ID and b["move"]==9 and s.get("approaching"):
        # Honda switched from walking to 619/901 or Oicho within three frames.
        if (action=="heavy" and phase=="approach_check" and cornered(s)
                and b.get("move_frame",0)<=4 and POKE_RANGE<gap(s)<=1.43):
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


def risky_neutral_poke(s):
    b=s["p2"]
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
    if risky_neutral_poke(s):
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


def startup_interrupted(move,events):
    first = AKI_STARTUP.get(move)
    if first is None:
        return False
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
    path = s.get("rush_path")
    known=NORMALS.get((b["id"],b["move"])) if s.get("known_normal") else None
    if (not (known or b["id"]==13 and 600<=b["move"]<650) or not s.get("recent_block")
            or a.get("blocked_move")!=b["move"] or s.get("burnout")
            or path and (path.count("/")<2 or remaining(b)>6)
            or a.get("blockstun",0)>2 or defending(s) or locked(s) or a.get("stop",0)
            or b.get("stop",0) or max(a["y"],b["y"])>.12 or gap(s)>.94):
        return False
    first,disadvantage = ((known.startup+known.active-1,-known.on_block) if known
                          else AKI_RECOVERY.get(b["move"],(0,0)))
    return (1<=disadvantage<=3 and b.get("move_frame",0)>=first
            and remaining(b)>a.get("blockstun",0))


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
            reach = POKE_RANGE if b["id"]==JURI_ID else 1.8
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
        if b["id"]==JURI_ID and normal:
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
    data=NORMALS.get((b["id"],b["move"]))
    # The released punch (638) drained Drive at frame 15 in 23 blocks.
    # The preceding charge (637) has variable duration.
    released=(b["id"],b["move"])==(ZANGIEF_ID,638)
    if not released and (data is None or not s.get("known_normal")):
        return None
    if (not 0<a["move"]<200 or a["combo"]
            or defending(s) or a.get("blockstun",0) or a.get("stop",0) or b.get("stop",0)
            or max(a["y"],b["y"])>.12 or a["drive"]<.5 or s.get("burnout")
            or not (cornered(s) or a["drive"]<=2) or gap(s)>(1.85 if released else data.reach)
            or s.get("read_lag_frames",0)>2):
        return None
    if b.get("move_frame",-1)<0:
        return None
    until=(15 if released else data.startup-1)-b["move_frame"]-s.get("read_lag_frames",0)
    lead = s.get("parry_lead",INPUT_DELAY)
    if until in (lead,lead+1) or released and until==lead+2:
        return "timed_parry_low" if not released and data.guard=="low" else "timed_parry"
    return None


def parry_punish(s):
    a,b=s["p1"],s["p2"]
    if (not s.get("parried_move") or s["parried_move"]!=b["move"] or locked(s)
            or defending(s) or a.get("stop",0) or b.get("stop",0) or a["combo"]
            or b.get("full_invuln",0) or max(a["y"],b["y"])>.12
            or not (0<a["move"]<200 or 480<=a["move"]<=489)):
        return None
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
    whiff = (600<=b["move"]<650 and b.get("move_frame",0)>=max(18,s.get("first_contact_frame",10)+6)
             or b["move"] in (715,717) and b.get("move_frame",0)>=10)
    return bool(whiff and remaining(b)>=18 and (not first or b["move_frame"]>=first[0]))


def sa3_started(events):
    return (any(e[1] in (1233,1234,1237,1238) for e in events)
            and max(e[4] for e in events) - min(e[4] for e in events) >= 2.9)


def hit_during(events,moves,target_move=None):
    for before,after in zip(events,events[1:]):
        if (len(before)>9 and len(after)>9 and 0<=after[0]-before[0]<=2
                and after[1] in moves and after[9]>before[9] and after[6]<before[6]
                and (target_move is None or before[2]==target_move)):
            return True
    return False


def throw_result(events,sent):
    if not sent:
        return "走近後取消"
    pairs = {(e[1],e[2]) for e in events}
    if (321,320) in pairs or (320,321) in pairs:
        return "投技被拆"
    starters = {715,717}
    holds = {(720,721),(722,721),(724,725),(726,725),(730,731)}
    for prev,cur in zip(events,events[1:]):
        if ((prev[1],prev[2]) in holds or (cur[1],cur[2]) in holds) and prev[6]-cur[6] >= 100:
            return "摔中"
    if not any(e[1] in starters for e in events):
        return "已按投，未確認起手"
    if any(prev[5]-cur[5] >= 100 for prev,cur in zip(events,events[1:])):
        return "投技被打斷"
    return "已出投，未確認摔中"


def throw_defense_result(action,events,fighter=None):
    if action=="break_throw":
        if any((e[1],e[2]) in ((320,321),(321,320)) for e in events):
            return "確認拆投"
        def caught(e):
            return connected_normal_throw(e[1],e[2],fighter) or (e[1],e[2]) in ((721,722),(725,726))
        if any((caught(e) or caught(prev))
               and prev[5]-e[5]>=100 for prev,e in zip(events,events[1:])):
            return "普通投命中"
        return "已輸入拆投，結果未確認"
    if fighter==HONDA_ID:
        for start in OICHO_START:
            if any((e[1],e[2])==(start+2,start+1) for e in events):
                return "大銀杏投命中"
        for start in OICHO_START:
            airborne=False
            for e in events:
                if len(e)<13 or e[2]!=start or e[12]<5:
                    airborne=False
                elif e[12]<=8 and e[11]>.12:
                    airborne=True
                elif airborne and e[12]>=9:
                    return "確認跳開大銀杏投"
        return "已輸入跳躍，結果未確認"
    if fighter==ZANGIEF_ID:
        for start in SPD_START:
            if any(e[1]==start+2 and e[2] in (start+1,start+3) for e in events):
                return "螺旋打樁機命中"
            if any(len(e)>=13 and e[2]==start and 8<=e[12]<=22 and e[11]>.12 for e in events):
                return "觀測到舞跳起、螺旋打樁機抓空"
        return "已輸入跳躍，結果未確認"
    if any((e[1],e[2])==(1002,1001) for e in events):
        return "指令投命中"
    airborne = any(len(e)>=13 and e[2]==1000 and 22<=e[12]<=25 and e[11]>.12 for e in events)
    whiff = any(len(e)>=13 and e[2]==1000 and e[12]>=26 for e in events)
    return "確認跳開指令投" if airborne and whiff else "已輸入跳躍，結果未確認"


class DriveExtension:
    """Confirmed normal -> cancel rush -> back heavy -> assist medium -> heavy
    Ryuuenbu -> light Shinobibachi. Advance on the game's own move and hit count."""
    def __init__(self,s,phase,finishes=False):
        a,b = s["p1"],s["p2"]
        link = (phase == "punish" and a["move"] == 616 and gap(s) <= 1.15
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
                if not combo_funded(s,3,self.finishes):
                    return None
                if not a.get("stop",0) and self.cancel_released is None:
                    self.cancel_released = frame
                if (age >= 30 or (self.cancel_released is not None
                                  and frame-self.cancel_released >= 9)):
                    return None
                return ("parry",) if age%6 < 3 else ()
        if self.stage == "rush":
            if move == 643:
                self.enter("back_heavy",s)
            elif move == 761 and a.get("move_frame",0) < 5:
                return ()
            elif move==761 and frame-self.entered<=24 and gap(s)>1.30:
                return ()
            elif move==761 and frame-self.entered <= 24:
                return (back,"heavy") if (frame-self.entered)%5 < 3 else (back,)
            else:
                return None
        if self.stage == "back_heavy":
            if move == 616 and self.medium_base is not None:
                self.hits = self.medium_base
                self.enter("medium",s)
            elif move == 643 and a["combo"] > self.hits:
                first_contact = self.medium_base is None
                self.medium_base = a["combo"]
                # Measure before pushback. At .86, 4HK against a grounded 268
                # repeatedly ended beyond the 1.23 range of the medium link.
                if (first_contact and a.get("move_frame",0)<=12 and
                        (s["p2"]["y"]>.15 or s["p2"]["move"]==268 and gap(s)>=.85)):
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
            if move in (1027,1033):
                self.enter("ryuuenbu",s)
            elif move == 616 and a["combo"] > self.hits:
                self.medium_hits = a["combo"]
                if not s.get("burnout") and not self.extra_cancel and s["p2"]["y"]<=.15 and gap(s)<=1.23:
                    if combo_funded(s,3):
                        self.extra_cancel = True
                        self.finishes = False
                        self.hits = a["combo"]
                        self.medium_base = self.medium_hits = self.cancel_released = None
                        self.enter("cancel",s)
                        return ("parry",)
                    if combo_funded(s,2) and a["sa"]>=2:
                        self.enter("od",s)
                        return (back,"assist","special")
                if 1<=a["sa"]<2 and abs(s["p2"]["x"])<WALL_NEAR and gap(s)<=.98 and not a.get("flames"):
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
                    if 2<=a["sa"]<3 and self.ryu_move in (1027,1033):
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
        if (self.stage == "finish" and move in (1012,1018) and a["sa"]>=3
                and self.finisher_base is not None and a["combo"]>self.finisher_base):
            if self.super_frame is None:
                self.super_frame = frame
            return ("down","heavy","special") if (frame-self.super_frame)%5<3 else ("down",)
        return ()


class AssistRoute:
    """One starter, then continue only while Mai's own combo is still live."""
    def __init__(self, action, start, phase="react", prefer_drive=True, rush_damage=None):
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

    def classify(self,events):
        if self.outcome!="no_confirm":
            return self.outcome
        moves = {e[1] for e in events}
        if self.action in RUSH_OPENERS and 760 not in moves:
            return "rush_no_dash"
        if self.action in RUSH_OPENERS and self.pressed is None:
            return "rush_no_attack"
        if self.action=="rush_throw":
            return throw_result(events,self.pressed is not None)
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
        if self.action=="rush_throw" or b["move"]==857 or b["move"]==855 and b.get("move_frame",0)<26:
            return False
        starter = (a["move"] in (613,614,615) if self.action=="quick_punish" else
                   a["move"]==643 if self.action=="rush" else
                   a["move"]==651 if self.action=="rush_overhead" else
                   a["move"]==623 if self.action in ("intercept","rush_low") else a["move"]==ASSIST_START[self.action])
        if self.phase=="fan_hit" and (not starter or a.get("move_frame",0)<5):
            self.confirm_combo,self.confirm_lost = a["combo"],b["lost"]
            return False
        return starter and a["combo"]>self.confirm_combo and b["lost"]>self.confirm_lost

    def raw_rush_opener(self,s):
        a,b = s["p1"],s["p2"]
        age = s["frame"]-self.start["frame"]
        toward = forward(s)
        back = "left" if toward=="right" else "right"
        if (age>55 or toward!=forward(self.start) or defending(s) or jump_threat(s) or 32<=b["move"]<=42
                or ground_threat(s,self.phase) or throw_response(s) or s.get("rush_path")):
            return None
        if a["move"]==760:
            self.rush_started = True
            rising = 330<=b["move"]<=342 and remaining(b)>10
            if self.action=="rush_throw":
                if throw_open(s,from_rush=True):
                    self.pressed = self.last_press = s["frame"]
                    return ("throw",)
                return (toward,)
            reach = 1.28 if self.action=="rush_low" else 1.04
            if a.get("move_frame",0)>=6 and gap(s)<=reach and b["y"]<=0.12 and not rising:
                self.pressed = self.last_press = s["frame"]
                self.press_blocks = b["blocks"]
                self.confirm_combo,self.confirm_lost = a["combo"],b["lost"]
                if self.action=="rush_overhead":
                    return (toward,"medium")
                return ("down","medium") if self.action=="rush_low" else (back,"heavy")
            return (toward,)
        if self.rush_started or age>32 or not raw_rush_allowed(s,self.action,start_gap=gap(self.start)):
            return None
        if (not can_spend(s,1) and a["move"] not in (480,481,489)
                or s.get("burnout") or a["drive"]<DRIVE_RESERVE+.5):
            return None
        # In the match log the second forward produced parry startup (480)
        # and no dash. Enter parry first and tap forward twice while holding it.
        if self.dash_frame is None:
            if a["move"] not in (480,481,489):
                return ("parry",)
            self.dash_frame = s["frame"]
        elif s["frame"]-self.dash_frame>=3:
            self.dash_step = min(3,self.dash_step+1)
            self.dash_frame = s["frame"]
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
            if self.phase in ("startup_check","input_check"):
                in_range = startup_check(s)==self.action
            elif self.phase.startswith("rush_") and rush_check(s)==self.action:
                in_range = True
            elif self.phase=="take_turn":
                in_range = self.action=="quick_punish" and take_turn(s)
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
        if self.action=="rush_overhead" and self.extension is None:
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
            funded=combo_funded(s,3,finishes)
            self.comparable = funded and not finishes
            prefer_drive=self.prefer_drive
            if prefer_drive is None:
                prefer_drive=not od_ender
            if funded and (prefer_drive or finishes):
                self.branch = "drive"
                self.extension = DriveExtension(s,self.phase,finishes)
        if (frame==self.confirmed and self.extension is None and not self.super_choice
                and od_ender):
            self.branch = "od_juggle"
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("od",s)
            self.extension.medium_hits = a["combo"]
        if (frame==self.confirmed and self.extension is None and not self.super_choice
                and a.get("flames") and a["move"] in (605,616,623) and a["sa"]<3
                and gap(s)<=1.45):
            self.branch = "stock_medium"
            self.extension = DriveExtension(s,self.phase)
            self.extension.enter("stock_medium",s)
            self.extension.medium_hits = a["combo"]
        if (frame==self.confirmed and self.extension is None and not self.super_choice and a["move"]==605
                and self.start["p2"]["id"]==ZANGIEF_ID and self.start["p2"]["move"] in SPD_START
                and gap(s)<=1.15 and b["y"]<=.12 and not can_spend(s,2)):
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
            if self.extension.rushed:
                return recovery_guard(s)
            self.extension = None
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
        if self.action in ("intercept","rush_low"):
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
    return {CHUN_LI_ID:"春麗", INGRID_ID:"Ingrid", HONDA_ID:"E. Honda", ZANGIEF_ID:"Zangief",13: "A.K.I.", JURI_ID: "Juri", MAI_ID: "Mai"}.get(fighter, f"角色 {fighter}")


def gap(s):
    return abs(s["p1"]["x"] - s["p2"]["x"])


def fan_setup(s):
    a,b = s["p1"],s["p2"]
    passive = 0<b["move"]<17 or 120<=b["move"]<190
    knockdown = 330<=b["move"]<=342 and remaining(b)>=24
    distance = gap(s)
    neutral = (passive and not (a["move"]==b["move"]==1) and b.get("move_frame",0)>=8
               and not s.get("recent_block") and ((b.get("input_bits",0) or 0)&~14)==0)
    return ((neutral or knockdown) and not locked(s) and not defending(s)
            and not s.get("fan_danger")
            and max(a["y"],b["y"])<=.12 and not a.get("blockstun",0)
            and not s.get("rush_path") and not s.get("pending_input") and not s.get("fan_in_flight")
            and not s.get("approaching") and distance >= (3.8 if cornered(s) else 2.55 if knockdown
                                                          else 3.0 if b["id"]==ZANGIEF_ID else 3.4))


def charge_window(s,action):
    b = s["p2"]
    long_knockdown = 330<=b["move"]<=342 and remaining(b)>=(52 if action=="double_fan" else 36)
    return long_knockdown or (gap(s)>=(4.4 if action=="double_fan" else 4.1)
                              and b.get("move_frame",0)>=12 and not 330<=b["move"]<=342)


def raw_rush_allowed(s,action=None,*,start_gap=0):
    b = s["p2"]
    if b["id"] not in (JURI_ID,CHUN_LI_ID,INGRID_ID):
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


def options(s, phase):
    choices = combat_options(s,phase)
    a,b = s["p1"],s["p2"]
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
    if b["move"]==855 and 0<=b.get("move_frame",-1)<14 and gap(s)<=2.15 and a["drive"]<1.5:
        return {"stand_guard":1}
    if phase == "punish":
        punish = punish_action(s,s.get("recent_block",False))
        if punish:
            return {punish:1}
    if raw_impact_window(s):
        return {"raw_di":1}
    if (s.get("di_wall_followup") and b["move"]==353 and gap(s)>1.35
            and a["move"]<200 and not locked(s) and not defending(s)):
        return {"walk":1}
    if phase=="take_turn" and take_turn(s):
        return {"quick_punish":1}
    if guard_saihasho(s) or s.get("ingrid_projectile_guard"):
        return {"bait_guard":1}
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
    if risky_neutral_poke(s):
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
    if (not cornered(s) and 0.8 <= a["drive"] <= 2 and not s.get("burnout") and
            1 <= s.get("frames_to_contact",0) <= 5 and gap(s)<=1.35
            and not a.get("blockstun",0) and not 480 <= a["move"] < 490):
        return {"timed_parry":1}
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
        normal=NORMALS.get((b["id"],b["move"]))
        recovery=(normal is not None and a.get("blocked_move")==b["move"] and s.get("recent_block")
                  and b.get("move_frame",0)>=normal.startup+normal.active-1)
        in_range = normal is None or gap(s)<=normal.reach+.35
        if (in_range and not recovery and not cornered(s) and can_spend(s,.5)
                and gap(s)>1.2 and not 480<=a["move"]<490):
            responses["parry"] = 1
        return responses
    if area == "close":
        weights["tech"] = 0.6
        if not throw_open(s):
            weights.pop("throw",None)
        elif throw_open(s):
            weights["throw"] = 9
    if b["y"] > 0.15:
        weights.pop("throw", None)
        weights.pop("tech", None)
        for key in ASSIST_START:
            weights.pop(key,None)
        weights["stand_guard"] = 5
    if area != "close":
        weights.update(retreat=0.5, guard=1.0)
        if phase not in ("after_block","after_our_blocked_hit") and fan_setup(s) and a["move"] not in (320,321):
            weights["fan"] = 12 if 0<b["life"]<=550 else 7
            if charge_window(s,"held_fan"):
                weights["held_fan"] = 10 if a.get("flames") else 6
            if can_spend(s,2) and (b["id"]!=ZANGIEF_ID or gap(s)>=3.4 or 330<=b["move"]<=342):
                weights["od_fan"] = 4
                if a["drive"]>=4 and charge_window(s,"double_fan"):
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


def inputs(action, toward):
    back = "left" if toward == "right" else "right"
    if action=="throw":
        return [(("throw",),3),((back,"down"),6)]
    if action in ("light", "medium", "tech", "guard"):
        return sequence(action, toward)
    if action == "break_throw":
        return [((back,"throw"),3),((back,"down"),5)]
    if action == "jump_grab":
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
        return [((back,"parry"),26),((back,"down"),3)]
    if action in ("timed_parry","timed_parry_low"):
        controls = (back,"down","parry") if action=="timed_parry_low" else (back,"parry")
        return [(controls,3),((back,"down"),3)]
    if action == "jump_over_di":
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
            CREATE TABLE IF NOT EXISTS conversion_routes(exchange_id INTEGER PRIMARY KEY,
                context TEXT, branch TEXT, comparable INTEGER, rush_started INTEGER);
            CREATE INDEX IF NOT EXISTS conversion_context ON conversion_routes(context,comparable,branch);
            CREATE TABLE IF NOT EXISTS system_events(round_id INTEGER, frame INTEGER, fighter INTEGER,
                move INTEGER, event TEXT, PRIMARY KEY(round_id,frame,event));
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
        self.our_block_frame = self.approach_until = None
        self.exhausted = False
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
            attempts.append(outcome == "interrupted" and taken >= 100)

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
            self.rush_path = self.rush_key = None
            self.our_block_frame = self.approach_until = None
            self.last_walk_press = self.last_throw_tech = None
            self.flames = 0 if full else None
            self.fan_frame = self.cover_frame = None
            self.fan_request = self.fan_action = self.cover_kind = None
            self.fan_danger_until = s["frame"]-1
            self.saihasho_until = -1
            self.saihasho_hits = 0
            self.saihasho_od = False
            self.ingrid_projectile_until = -1
        a,b = s["p1"],s["p2"]
        prior = self.last["p1"]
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
        if (self.perfect_contact and (s["frame"]-self.perfect_contact[0]>60
                or b["move"]!=self.perfect_contact[1] or a.get("hitstun",0) or a["move"]>=600)):
            self.perfect_contact=None
        s["parried_move"]=self.perfect_contact[1] if self.perfect_contact else None
        if a["move"] in (855,856,857):
            for label,states in (("di_crumple",(276,277)),("wall_splat",(284,285)),("wall_stun",(293,294))):
                if b["move"] in states and previous_b["move"] not in states:
                    system_event=label
        elif b["move"] in (855,856,857) and a["move"] in (293,294) and prior["move"] not in (293,294):
            system_event="received_wall_stun"
        if system_event:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO system_events VALUES(?,?,?,?,?)",
                    (self.round_id,s["frame"],b["id"],b["move"] if system_event=="perfect_parry" else previous_b["move"],system_event))
        self.observe_input(s,self.last)
        elapsed = s["frame"]-self.last["frame"]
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
        if 0 < elapsed <= 6 and forward(s) == forward(self.last):
            advance = (previous_b["x"] - b["x"]) * (1 if forward(s) == "right" else -1)
            s["air_retreating"] = b["y"]>.12 and advance < -.008*elapsed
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

    def finish_round(self,s,result):
        dealt,taken=damage(self.first,s)
        with self.db:
            self.save_reads()
            self.db.execute("""UPDATE rounds SET dealt=?, taken=?, result=?,
                flawless=CASE WHEN complete_start=1 AND mode IN (3,4)
                THEN (?='win' AND ?=0) ELSE NULL END WHERE id=?""",
                            (dealt,taken,result,result,taken,self.round_id))
        self.first = self.round_id = self.last_block = None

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
        if route is None or route.confirmed is None:
            reward -= 0.009*drive + 0.025*sa
        if action=="walk" or action in RUSH_OPENERS:
            reward += 0.012 * min(1,max(0,gap(start)-gap(end)))
        if cornered(start) and not cornered(end) and taken == 0 and end["p1"]["life"] > 0:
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
                                (inserted.lastrowid,throw_result(events,throw_input)))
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
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='system_events'").fetchone():
                names={"perfect_parry":"精準招架訊號","di_crumple":"DI 崩地","wall_splat":"DI 撞牆",
                       "wall_stun":"對手力竭撞暈","received_wall_stun":"舞力竭撞暈"}
                for event,n in db.execute("""SELECT event,COUNT(*) FROM system_events
                        WHERE (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY event""",
                        (fighter,fighter,move,move)):
                    print(f"{names.get(event,event)} {n} 次。")
            for action,n,dealt,taken in db.execute("""SELECT action,COUNT(*),SUM(dealt),SUM(taken) FROM exchanges
                    WHERE action IN ('raw_di','counter_di','impact_sa1','impact_sa2','timed_parry','timed_parry_low')
                    AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?) GROUP BY action""",(fighter,fighter,move,move)):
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
                for raw, in db.execute("""SELECT events_json FROM exchanges WHERE action=?
                        AND (? IS NULL OR fighter=?) AND (? IS NULL OR move=?)""",(action,fighter,fighter,move,move)):
                    attempts+=1
                    hits+=hit_during(json.loads(raw),motions,855)
                if attempts:
                    print(f"{label} 破 DI 嘗試 {attempts} 次，觀測到 {label} 在對手 DI 動作中命中 {hits} 次。")
            for trigger,label in (("input_check","輸入辨識"),("startup_check","招式起手")):
                n = hits = cuts = verifiable = 0
                for opponent,enemy,peak,raw in db.execute("""SELECT fighter,move,max_hits,events_json FROM exchanges
                        JOIN combo_routes ON exchange_id=id WHERE phase=? AND (? IS NULL OR fighter=?)
                        AND (? IS NULL OR move=?)""",(trigger,fighter,fighter,move,move)):
                    n+=1
                    hits+=peak>0
                    if opponent==13 and enemy in AKI_STARTUP:
                        verifiable+=1
                        cuts+=startup_interrupted(enemy,json.loads(raw))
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
