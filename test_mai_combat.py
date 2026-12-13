import copy
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mai_combat import AssistRoute, FanCast, Notebook, WalkThrow, aki_super, ground_threat, inputs, locked, options, punish_action, throw_window, throw_result


def sample():
    fighter = dict(id=1, move=600, x=0, y=0, hp=1, life=10000, max_life=10000,
                   drive=6, sa=3, blocks=0, blocked_move=-1, lost=0,
                   combo=0, damage_type=0, hitstun=0, blockstun=0, stop=0,
                   move_frame=20, margin=20, flame_style=0)
    return dict(session=50, frame=10, mode=3, round=1,
                p1=fighter.copy(), p2=dict(fighter, id=2, x=0.7))


def finish(s, dealt, taken):
    s = copy.deepcopy(s)
    s["frame"] += 10
    for side, amount in (("p1",taken),("p2",dealt)):
        f = s[side]
        f["life"] -= amount
        f["hp"] = f["life"]/f["max_life"]
        f["lost"] += amount
    return s


class CombatTest(unittest.TestCase):
    def test_jamie_sweep_guards_both_hits_then_allows_in_range_punish(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,blocked_move=638)
            b.update(id=m.JAMIE_ID,move=638,x=1.97*side,margin=43)
            for frame in (0,8,12,14):
                b["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(m.recovery_guard(s),("left" if side==1 else "right","down"))
                b["x"]=.9*side
                self.assertIsNone(punish_action(s,True))
                b["x"]=1.97*side
            b["move_frame"]=15
            self.assertIsNone(m.mai_strike_guard(s))
            self.assertIsNone(punish_action(s,True))
            b["x"]=.9*side
            self.assertEqual(punish_action(s,True),"medium")

    def test_jamie_close_special_recovery_and_corner_heavy(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=1032,move_frame=44,margin=47)
            b.update(id=m.JAMIE_ID,move=5,x=.7*side,life=336)
            self.assertEqual(options(s,"react"),{"guard":1})
            a["move_frame"]=47
            self.assertNotEqual(options(s,"react"),{"guard":1})
            a.update(move=5,move_frame=0,x=-6.95*side)
            b.update(move=9,x=a["x"]+1.38*side,input_bits=4 if side==1 else 8)
            self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),m.INPUT_DELAY)
            self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)
            b.update(move=617,move_frame=0)
            self.assertIn(next(iter(options(s,"react"))),("guard","timed_parry"))

    def test_jamie_burnout_di_throw_window(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            s["burnout"]=True
            a,b=s["p1"],s["p2"]
            a.update(move=125,x=-7.2*side,drive=4.6,sa=.7)
            b.update(id=m.JAMIE_ID,move=862,x=a["x"]+.7*side)
            for frame,stun,can_throw in ((15,5,False),(16,4,True),(17,3,True),(18,2,False)):
                a["blockstun"]=stun
                b["move_frame"]=frame
                self.assertEqual(m.impact_response(s)=="back_throw",can_throw)
            a["blockstun"]=4
            b["move_frame"]=16
            self.assertEqual(options(s,"after_block"),{"back_throw":1})
            for field,value in (("throw_invuln",1),("full_invuln",1),("stop",1),("y",.5),("x",a["x"]+.9*side)):
                original=b.get(field,0)
                b[field]=value
                self.assertNotEqual(m.impact_response(s),"back_throw")
                b[field]=original
            s["read_lag_frames"]=2
            self.assertNotEqual(m.impact_response(s),"back_throw")

    def test_jamie_stationary_pokes_wait_for_crouching_mk(self):
        import mai_combat as m
        for side in (-1,1):
            for action,distance,mai_frame,enemy_frame,wait in (
                    ("standing_medium",1.443,17,33,5),("intercept",1.209,0,41,3)):
                s=sample()
                a,b=s["p1"],s["p2"]
                a.update(move=5,move_frame=mai_frame)
                b.update(id=m.JAMIE_ID,move=5,x=side*distance,move_frame=enemy_frame,input_bits=10 if side==1 else 6)
                self.assertEqual(m.opener_watch_frames(s,action,"react"),wait)
                for phase in ("punish","rush_raw"):
                    self.assertEqual(m.opener_watch_frames(s,action,phase),0)
                b.update(move=635,move_frame=0)
                self.assertEqual(options(s,"react"),{"guard":1})

    def test_jamie_blocked_kick_watch_ends_on_block_whiff_or_free_movement(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=623,move_frame=25,margin=28)
        b.update(id=m.JAMIE_ID,move=603,move_frame=3,blocked_move=623)
        route=AssistRoute("intercept",s)
        route.outcome="blocked"
        self.assertTrue(route.awaiting_block_punish(s))
        a.update(move=175,blockstun=10)
        self.assertFalse(route.awaiting_block_punish(s))
        a.update(move=623,blockstun=0)
        b["move_frame"]=6
        self.assertFalse(route.awaiting_block_punish(s))
        b["move_frame"]=3
        a["move_frame"]=28
        self.assertFalse(route.awaiting_block_punish(s))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_jamie_block_punish_counts_connected_hits_once_and_reloads_poke_risk(self):
        import itertools
        import mai_combat as m
        import mai_trainer as trainer
        start=sample()
        start["p1"].update(id=m.MAI_ID,move=9,move_frame=4)
        start["p2"].update(id=m.JAMIE_ID,move=5,move_frame=9,x=1.31,input_bits=10)
        blocked=copy.deepcopy(start)
        blocked["frame"]+=38
        blocked["p1"].update(move=623,move_frame=25,margin=28)
        blocked["p2"].update(move=603,move_frame=3,blocked_move=623,blocks=1)
        jab=finish(blocked,0,342)
        jab["frame"]=blocked["frame"]+1
        jab["p1"].update(move=212,move_frame=0,margin=3,hitstun=0)
        jab["p2"].update(move_frame=4,combo=1)
        ender=finish(jab,0,1458)
        ender["p1"].update(move=253)
        ender["p2"].update(move=976,combo=10)
        neutral=copy.deepcopy(ender)
        neutral["frame"]+=1
        neutral["p1"]["move"]=5
        neutral["p2"].update(move=5,combo=0)
        feed,keys,hotkeys=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[start,copy.deepcopy(start),blocked,jab,ender,neutral]
        hotkeys.poll.side_effect=itertools.chain([True],itertools.repeat(False))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"test.sqlite3"
            book=Notebook(path)
            with (patch.object(m,"Notebook",return_value=book),
                  patch.object(book,"context",return_value=("react",5)),
                  patch.object(book,"choose",return_value="intercept"),
                  patch.object(trainer,"game_window",return_value=7),
                  patch.object(trainer.user32,"GetForegroundWindow",return_value=7),
                  patch.object(trainer,"Keyboard",return_value=keys),
                  patch.object(trainer.time,"monotonic",side_effect=itertools.count()),
                  patch.object(trainer.time,"sleep"),patch("builtins.print")):
                with self.assertRaises(StopIteration):
                    trainer.train_combat({"keys":{}},hotkeys,feed)
            loaded=Notebook(path)
            with closing(loaded.db) as db:
                self.assertEqual(db.execute("SELECT action,taken,outcome FROM exchanges JOIN combo_routes ON exchange_id=id").fetchall(),
                                 [("intercept",1800,"blocked")])
                self.assertLess(db.execute("SELECT reward FROM exchanges").fetchone()[0],0)
                self.assertEqual(list(loaded.poke_history[loaded.poke_context(start)]),[True])

    def test_jamie_air_travel_rejects_crossup_and_keeps_frontal_dp(self):
        import mai_combat as m
        for side in (1,-1):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            previous=sample()
            previous["p1"].update(move=13,x=6.91*side)
            previous["p2"].update(id=m.JAMIE_ID,move=37,x=7.60*side,y=.25)
            book.observe(previous)
            s=copy.deepcopy(previous)
            s["frame"]+=3
            s["p1"]["x"]=6.80*side
            s["p2"].update(x=7.45*side,y=.80,move_frame=4)
            book.observe(s)
            self.assertAlmostEqual(s["air_advance_per_frame"],.05)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            self.assertEqual(m.recovery_guard(s),("left" if side==1 else "right",))
            duplicate=copy.deepcopy(s)
            book.observe(duplicate)
            self.assertEqual(options(duplicate,"react"),{"stand_guard":1})
            crossed=copy.deepcopy(s)
            crossed["frame"]+=4
            crossed["p2"]["x"]=6.74*side
            book.observe(crossed)
            self.assertIsNone(crossed["air_advance_per_frame"])
            self.assertEqual(m.recovery_guard(crossed),("right" if side==1 else "left",))
            s["p2"].update(move=36,move_frame=24,x=s["p1"]["x"]+1.03*side,y=1.97)
            self.assertIn("anti_air",options(s,"react"))

    def test_jamie_walk_throw_rechecked_before_crouching_mk(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=13,move_frame=0,throw_invuln=2)
            b.update(id=m.JAMIE_ID,x=.997*side,move=9,move_frame=10,input_bits=4 if side==1 else 8)
            self.assertEqual(m.opener_watch_frames(s,"intercept","after_block"),m.INPUT_DELAY)
            self.assertEqual(m.opener_watch_frames(s,"intercept","punish"),0)
            b.update(move=715,move_frame=0)
            self.assertEqual(options(s,"after_block"),{"break_throw":1})
            b["x"]=1.04*side
            self.assertFalse(throw_window(s))
            b.update(move=717,x=.997*side)
            self.assertFalse(throw_window(s))
            b.update(move=715,x=.814*side)
            self.assertTrue(throw_window(s))

    def test_jamie_walking_into_held_crouch_checks_before_poke(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            s["p1"].update(move=9,move_frame=7)
            b=s["p2"]
            b.update(id=m.JAMIE_ID,move=5,x=1.33*side,move_frame=33,input_bits=10 if side==1 else 6)
            self.assertEqual(m.opener_watch_frames(s,"intercept","react"),m.INPUT_DELAY)
            b["move_frame"]=25
            self.assertEqual(m.opener_watch_frames(s,"intercept","react"),0)
            b.update(move=m.JAMIE_STANDING_HP,move_frame=0,x=1.23*side)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_jamie_corner_di_uses_motion_and_available_meter(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=157,x=-7.65*side,drive=.88,sa=2)
            b.update(id=m.JAMIE_ID,move=862,move_frame=0,x=a["x"]+1.26*side)
            self.assertIsNone(m.impact_response(s))
            b.update(move_frame=1,x=a["x"]+.83*side)
            self.assertEqual(options(s,"react"),{"impact_sa1":1})
            a.update(drive=2.09,sa=1.2)
            b.update(move_frame=16)
            self.assertEqual(options(s,"react"),{"counter_di":1})
            b.update(move_frame=25)
            self.assertIsNone(m.impact_response(s))
            b.update(id=m.MARISA_ID,move_frame=1)
            self.assertIsNone(m.impact_response(s))
            b["move"]=855
            self.assertIsNotNone(m.impact_response(s))

    def test_jamie_overhead_and_moving_kick_keep_guard(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=171,x=-7.27*side)
            b.update(id=m.JAMIE_ID,move=660,move_frame=8,x=a["x"]+1.52*side)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            back="left" if side==1 else "right"
            self.assertEqual(m.recovery_guard(s),(back,))
            b.update(move=661,move_frame=0)
            self.assertEqual(m.recovery_guard(s),(back,))
            b.update(move=617,move_frame=2,x=a["x"]+1.779*side)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(m.recovery_guard(s),(back,"down"))

    def test_jamie_close_check_and_throw_startup(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=174,x=-7.65)
        b.update(id=m.JAMIE_ID,move=9,x=-6.915,input_bits=4)
        self.assertEqual(m.opener_watch_frames(s,"intercept","after_block"),3)
        a.update(move=5,move_frame=0,throw_invuln=2)
        b.update(move=5,x=a["x"]+.843,input_bits=10)
        self.assertEqual(m.opener_watch_frames(s,"intercept","after_block"),3)
        b.update(move=715,move_frame=0)
        self.assertEqual(options(s,"after_block"),{"break_throw":1})
        a.update(move=6)
        b.update(move=9,x=a["x"]+1.185,input_bits=4)
        self.assertEqual(m.opener_watch_frames(s,"intercept","react"),3)
        self.assertEqual(m.opener_watch_frames(s,"intercept","punish"),0)

    def test_jamie_wakeup_does_not_buffer_medium_or_chase_back_throw(self):
        import mai_combat as m
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=340,move_frame=27,margin=30,x=-7.65)
        b.update(id=m.JAMIE_ID,move=17,x=-6.95)
        book.observe(s)
        self.assertEqual(options(s,"react"),{"guard":1})
        rose=copy.deepcopy(s)
        rose["frame"]+=3
        rose["p1"].update(move=5,move_frame=0)
        rose["p2"].update(move=13,move_frame=2,x=-6.88,input_bits=8)
        book.observe(rose)
        self.assertTrue(rose["mai_just_rose"])
        self.assertFalse(m.throw_open(rose))
        self.assertEqual(options(rose,"after_block"),{"guard":1})

    def test_jamie_rush_needs_cover_until_second_tap(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            s["p1"].update(move=5,x=0)
            s["p2"].update(id=m.JAMIE_ID,move=13,x=1.77*side)
            for action in m.RUSH_OPENERS:
                self.assertIsNone(AssistRoute(action,s).step(s))
            covered=dict(s,fan_in_flight=True)
            route=AssistRoute("rush_low",covered)
            self.assertEqual(route.step(covered),("parry",))
            t=copy.deepcopy(s)
            t["frame"]+=4
            t["p1"]["move"]=480
            t["p2"].update(move=5,x=1.42*side)
            self.assertIsNone(route.step(t))
            self.assertIsNone(route.second_forward_frame)
            s["p2"].update(move=340,margin=30,move_frame=9,x=1.733*side)
            self.assertTrue(m.raw_rush_allowed(s,"rush_overhead"))
            s["p2"]["move_frame"]=29
            self.assertFalse(m.raw_rush_allowed(s,"rush_overhead"))

    def test_jamie_standing_hp_multihit_and_whiff(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=m.JAMIE_ID,move=610,x=.90,margin=34)
        for frame in (0,4,5,6,9,11,13):
            s["p2"]["move_frame"]=frame
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertIsNone(punish_action(s,False))
        s["p2"]["move_frame"]=16
        self.assertIsNotNone(punish_action(s,False))
        s["p1"].update(move=125,blocked_move=610,blockstun=2)
        self.assertIsNone(punish_action(s,True))
        self.assertFalse(m.medium_punish(s))

    def test_jamie_midrange_opener_watch(self):
        import mai_combat as m
        for side in (1,-1):
            for action,phase,mai_move,target,dist,reply,wait in (
                    ("intercept","react",5,5,1.339,608,3),
                    ("standing_medium","react",9,5,1.415,635,4),
                    ("intercept","after_block",177,9,1.315,610,3)):
                s=sample()
                s["approaching"]=target==9
                a,b=s["p1"],s["p2"]
                a.update(move=mai_move,move_frame=2,x=(7.65-dist)*side)
                toward=4 if side==1 else 8
                down_back=10 if side==1 else 6
                b.update(id=m.JAMIE_ID,move=target,x=7.65*side,input_bits=toward if target==9 else down_back)
                self.assertEqual(m.opener_watch_frames(s,action,phase),wait)
                self.assertEqual(m.opener_watch_frames(s,action,"punish"),0)
                b.update(move=reply,move_frame=0)
                self.assertEqual(options(s,phase),{"guard":1})

    def test_jamie_corner_life_lead_keeps_ground_and_anti_air(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=9,x=5.33,life=4337)
        s["p2"].update(id=m.JAMIE_ID,move=5,x=7.65,life=959,input_bits=10)
        self.assertEqual(options(dict(s,walk_repress=True),"react"),{"bait_guard":1})
        self.assertEqual(options(s,"react"),{"walk":1})
        s["p2"].update(move=36,y=.85,x=6.6)
        self.assertIn("anti_air",options(s,"react"))

    def test_marisa_crouch_stops_uncovered_rush_before_dash(self):
        import mai_combat as m
        for side in (-1,1):
            for action,x,distance in (("rush_overhead",-5.72,1.409),("rush",-7.13,1.744),("rush_low",-2.49,2.217)):
                with self.subTest(side=side,action=action):
                    s=sample()
                    a,b=s["p1"],s["p2"]
                    a.update(move=5,x=x*side)
                    b.update(id=m.MARISA_ID,move=5,x=(x+distance)*side,input_bits=10 if side==1 else 6)
                    self.assertIsNone(AssistRoute(action,s).step(s))
                    covered=dict(s,fan_in_flight=True)
                    route=AssistRoute(action,covered)
                    self.assertEqual(route.step(covered),("parry",))
                    self.assertIsNone(route.step(s))
                    self.assertIsNone(route.second_forward_frame)
                    b.update(move=176,blockstun=2)
                    self.assertFalse(m.raw_rush_allowed(s,action))
                    b["blockstun"]=50
                    self.assertTrue(m.raw_rush_allowed(s,action))

    def test_marisa_corner_trade_and_pre_di_kick_watch(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=9,move_frame=3,x=-7.42)
        b.update(id=m.MARISA_ID,move=5,x=a["x"]+1.46,input_bits=10)
        self.assertEqual(m.opener_watch_frames(s,"standing_medium","react"),m.INPUT_DELAY)
        b.update(move=855,move_frame=0)
        self.assertEqual(options(s,"react"),{"counter_di":1})
        s["burnout"]=True
        a.update(move=516,life=1283)
        b.update(move=5,x=a["x"]+1.419)
        self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),3)
        a["life"]=803
        self.assertGreaterEqual(m.opener_watch_frames(s,"heavy","approach_check"),4)
        self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)

    def test_marisa_burnout_corner_di_throw_and_retreat(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            s["burnout"]=True
            a,b=s["p1"],s["p2"]
            a.update(move=112,x=-7.65*side,blockstun=4,sa=.29)
            b.update(id=m.MARISA_ID,move=855,move_frame=14,x=-6.90*side)
            self.assertEqual(options(s,"after_block"),{"back_throw":1})
            b["throw_invuln"]=1
            self.assertEqual(m.impact_response(s),"jump_over_di")
            b.update(throw_invuln=0,move_frame=21)
            self.assertIsNone(m.impact_response(s))
            a.update(move=512,blockstun=0)
            b.update(move=13,move_frame=0,x=a["x"]+1.75*side,input_bits=8 if side==1 else 4)
            self.assertTrue(m.reclaim_space(s))
            b.update(move=604,move_frame=0)
            self.assertFalse(m.marisa_retreat_space(s))

    def test_marisa_corner_attack_startups_and_confirmed_openers(self):
        import mai_combat as m
        # Mai motion/frame, Marisa motion/frame, gap, planned attack, observed reply.
        cases = [
            (9,3,9,9,1.416,"heavy",625,1.277),
            (9,1,9,7,1.399,"heavy",613,1.260),
            (9,9,4,16,1.383,"heavy",625,1.283),
            (5,0,5,20,1.302,"intercept",604,1.302),
            (5,0,13,3,1.337,"intercept",600,1.325),
            (9,7,9,25,1.401,"heavy",None,None),
            (5,0,9,4,1.146,"intercept",None,None),
        ]
        for side in (1,-1):
            for am,af,bm,bf,distance,action,reply,reply_distance in cases:
                with self.subTest(side=side,action=action,distance=distance):
                    s=sample()
                    a,b=s["p1"],s["p2"]
                    a.update(id=m.MAI_ID,move=am,move_frame=af,x=-6.54*side)
                    back=8 if side==1 else 4
                    direction={4:back|2,5:back|2,9:4 if side==1 else 8,13:back}[bm]
                    s["approaching"]=bm==9
                    b.update(id=m.MARISA_ID,move=bm,move_frame=bf,x=a["x"]+distance*side,input_bits=direction)
                    wait=m.opener_watch_frames(s,action,"approach_check")
                    if reply is None:
                        self.assertEqual(wait,0)
                        self.assertIn(action,options(s,"approach_check"))
                    else:
                        self.assertEqual(wait,m.INPUT_DELAY)
                        self.assertEqual(m.opener_watch_frames(s,action,"punish"),0)
                        b.update(move=reply,move_frame=0,x=a["x"]+reply_distance*side)
                        self.assertEqual(options(s,"react"),{"guard":1})

    def test_marisa_overhead_rechecks_walk_in_before_dash(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=4)
        s["p2"].update(id=m.MARISA_ID,move=5,move_frame=0,x=1.966)
        route=AssistRoute("rush_overhead",s)
        self.assertEqual(route.step(s),("parry",))
        approach=copy.deepcopy(s)
        approach["frame"]+=1
        approach["p2"].update(move=9,x=1.79)
        self.assertIsNone(route.step(approach))
        self.assertIsNone(route.second_forward_frame)
        s["p2"].update(move_frame=9,x=1.941)
        self.assertNotIn("rush_overhead",options(s,"react"))
        self.assertIsNone(AssistRoute("rush_overhead",s).step(s))
        self.assertTrue(m.raw_rush_allowed(dict(s,fan_in_flight=True),"rush_overhead"))
        s["p2"]["x"]=1.732
        self.assertTrue(m.raw_rush_allowed(s,"rush_overhead"))

    def test_marisa_retreat_to_crouch_aborts_low_rush_and_retry(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=4,drive=2.84)
        s["p2"].update(id=m.MARISA_ID,move=13,x=2.26,move_frame=0)
        self.assertIsNone(AssistRoute("rush_low",s).step(s))
        s["p1"]["drive"]=5.97
        s["p2"].update(x=1.84,move_frame=6)
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        book.observe(s)
        route=AssistRoute("rush_low",s)
        self.assertEqual(route.step(s),("parry",))
        crouch=copy.deepcopy(s)
        crouch["frame"]+=3
        crouch["p2"].update(move=5,move_frame=0,x=1.894)
        book.observe(crouch)
        self.assertIsNone(route.step(crouch))
        self.assertIsNone(route.second_forward_frame)
        self.assertNotIn("rush_low",options(crouch,"react"))
        self.assertTrue(m.raw_rush_allowed(dict(crouch,fan_in_flight=True),"rush_low"))
        s["p2"]["x"]=1.48
        self.assertTrue(m.raw_rush_allowed(s,"rush_low"))

    def test_marisa_burnout_corner_di_requires_actionable_frames(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            s.update(burnout=True,read_lag_frames=0)
            a,b=s["p1"],s["p2"]
            a.update(move=125,x=-7.03*side,blockstun=3,sa=1.4)
            b.update(id=m.MARISA_ID,move=855,move_frame=17,x=-5.45*side)
            self.assertEqual(options(s,"after_block"),{"impact_sa1":1})
            a.update(sa=.8,blockstun=4)
            b["move_frame"]=16
            self.assertEqual(options(s,"after_block"),{"jump_over_di":1})
            self.assertGreaterEqual(inputs("jump_over_di","right",s)[0][1],4+m.INPUT_DELAY)
            b["move_frame"]=22
            self.assertIsNone(m.impact_response(s))
            b.update(move=13,move_frame=2,x=a["x"]+2.77*side,input_bits=8 if side==1 else 4)
            a.update(move=4,blockstun=0,drive=.06)
            self.assertTrue(m.reclaim_space(dict(s,burnout=False)))
            b["move"]=937
            self.assertFalse(m.reclaim_space(dict(s,burnout=False)))

    def test_marisa_stance_followups_and_crouch_light_kick(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=5)
        b.update(id=m.MARISA_ID,move=958,move_frame=5,x=.75)
        for side,back in ((1,"left"),(-1,"right")):
            b["x"]=side*.75
            b["move"]=958
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            self.assertEqual(m.recovery_guard(s),(back,))
            b["move"]=633
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(m.recovery_guard(s),(back,"down"))
        b.update(move=964,move_frame=0)
        self.assertEqual(options(s,"react"),{"jump_grab":1})
        a.update(move=1052,move_frame=12,margin=15)
        self.assertIsNone(m.throw_response(s))
        a["move"]=5
        b["move_frame"]=3
        self.assertIsNone(m.throw_response(s))
        b.update(move=952,move_frame=0)
        self.assertIsNone(m.throw_response(s))

    def test_marisa_normal_rush_rechecks_crouch_and_follows_fresh_retreat(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=155,move_frame=22)
            b.update(id=m.MARISA_ID,x=2.04*side,move=6,move_frame=1)
            route=AssistRoute("rush",s,"after_block")
            self.assertEqual(route.step(s),("parry",))
            t=copy.deepcopy(s)
            t["frame"]+=4
            t["p1"]["move"]=480
            t["p2"].update(move=13,x=2.145*side)
            self.assertIn("parry",route.step(t))
            t["frame"]+=3
            t["p2"].update(move=5,x=2.199*side)
            self.assertIsNone(route.step(t))
            self.assertIsNone(route.second_forward_frame)
            a.update(move=9,move_frame=3)
            b.update(move=13,move_frame=0,x=1.764*side,input_bits=8 if side==1 else 4)
            self.assertFalse(m.raw_rush_allowed(s,"rush"))
            self.assertTrue(m.raw_rush_allowed(dict(s,fan_in_flight=True),"rush"))
            b.update(life=1,x=1.734*side)
            a["move_frame"]=14
            self.assertTrue(m.raw_rush_allowed(s,"rush"))

    def test_marisa_burnout_heavy_and_retreat_into_standing_mk(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(x=-6.48*side,move=516)
            b.update(id=m.MARISA_ID,x=a["x"]+1.375*side,move=9,input_bits=4 if side==1 else 8,life=354)
            s.update(burnout=True,approaching=True)
            self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),3)
            self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)
            b.update(move=625,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            s.update(burnout=False,known_normal=True,marisa_after_retreat=True)
            a.update(move=157)
            b.update(move=615,move_frame=0,x=a["x"]+1.943*side)
            self.assertEqual(options(s,"react"),{"guard":1})
            b.update(move_frame=6,x=a["x"]+1.495*side)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["marisa_after_retreat"]=False
            self.assertEqual(options(s,"react"),{"timed_parry":1})

    def test_marisa_reversal_scores_position_after_followup(self):
        import mai_combat as m
        for escaped,pressed,label,bonus in (
                (True,False,"reversal_escape",.05),(True,True,"reversal_escape_under_pressure",0),
                (False,True,"reversal_still_cornered",-.05)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(x=-7.65,move=155)
            s["p2"].update(x=-6.65,id=m.MARISA_ID,move=936)
            book.observe(s)
            end=finish(s,500,0)
            end["p1"].update(x=-6.69,drive=4,move=851)
            end["p2"].update(x=-3.9,move=340)
            ev=[[end["frame"],851,340,4,3,10000,9500,0,0,0]]
            book.record(book.round_id,s,end,"drive_reversal","after_block",936,ev)
            initial=book.db.execute("select reward from exchanges").fetchone()[0]
            t=copy.deepcopy(end)
            t["frame"]+=59
            book.observe(t)
            self.assertIsNotNone(book.reversal_review)
            t=copy.deepcopy(t)
            t["frame"]+=1
            t["p1"].update(x=-5.5 if escaped else -7,blocks=int(pressed))
            book.observe(t)
            book.observe(copy.deepcopy(t))
            self.assertIsNone(book.reversal_review)
            self.assertEqual(book.db.execute("select event from system_events where event like 'reversal_%'").fetchall(),[(label,)])
            self.assertAlmostEqual(book.db.execute("select reward from exchanges").fetchone()[0],initial+bonus)

    def test_marisa_long_low_rush_stops_before_second_forward(self):
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=155,drive=3.33)
            s["p2"].update(id=17,x=2.11*side,move=13)
            route=AssistRoute("rush_low",s,"after_block")
            self.assertEqual(route.step(s),("parry",))
            t=copy.deepcopy(s)
            t["p1"].update(move=480)
            t["frame"]+=3
            toward="right" if side==1 else "left"
            self.assertEqual(route.step(t),(toward,"parry"))
            t["frame"]+=3
            self.assertEqual(route.step(t),("parry",))
            t["frame"]+=3
            t["p2"].update(move=9,x=1.96*side)
            self.assertIsNone(route.step(t))
            self.assertIsNone(route.second_forward_frame)
            self.assertEqual(route.step(dict(t,fan_in_flight=True)),(toward,"parry"))

    def test_marisa_rush_throw_checks_travel_and_remaining_wakeup_frames(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=9)
        s["p2"].update(id=m.MARISA_ID,move=340,move_frame=10,margin=30,x=2.237)
        self.assertIsNone(AssistRoute("rush_throw",s).step(s))
        self.assertNotIn("rush_throw",options(s,"react"))
        s["p2"]["x"]=.8
        self.assertFalse(m.raw_rush_allowed(s,"rush_throw"))
        s["p2"]["margin"]=36
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw"))
        s["p2"]["x"]=2.237
        self.assertFalse(m.raw_rush_allowed(s,"rush_throw"))
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw",setup_elapsed=7))
        s["p1"]["move"]=760
        s["p2"].update(x=.75,move_frame=35)
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw"))

    def test_marisa_scaled_punish_compares_damage_per_drive_and_lethal(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=623,drive=5.214,sa=.4)
        s["p2"]["id"]=m.MARISA_ID
        ctx=lambda drive: m.distinguish_scaled_kick(m.recipe_context(623,1.1,0,0,drive,.4,1,"punish"),300)
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        for _ in range(2):
            book.remember_recipe(ctx(5),"drive",750)
            book.remember_recipe(ctx(4),"light_ryu",256)
        pool=["drive","light_ryu"]
        self.assertEqual(book.pick_recipe(s,ctx(5),pool),"light_ryu")
        s["p2"]["life"]=700
        self.assertEqual(book.pick_recipe(s,ctx(5),pool),"drive")
        s["p2"]["life"]=250
        self.assertEqual(book.pick_recipe(s,ctx(5),pool),"light_ryu")
        s["p2"]["life"]=10000
        s["p1"]["drive"]=6
        self.assertEqual(book.pick_recipe(s,ctx(5),pool),"drive")
        s["p1"]["drive"]=5.214
        for _ in range(2):
            book.remember_recipe(ctx(5),"drc_no_sa",950)
        self.assertEqual(book.pick_recipe(s,ctx(5),pool+["drc_no_sa"]),"drc_no_sa")

    def test_marisa_intercept_and_burnout_medium_wait_for_startup(self):
        import mai_combat as m
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(x=-7*side,move=5,move_frame=18)
            b.update(id=m.MARISA_ID,x=a["x"]+1.205*side,move=5,move_frame=7,input_bits=10 if side==1 else 6)
            self.assertEqual(m.opener_watch_frames(s,"intercept","react"),3)
            b.update(move=625,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            b.update(move=5,move_frame=21)
            self.assertEqual(m.opener_watch_frames(s,"intercept","react"),0)
            a.update(move=9)
            b.update(move=9,input_bits=4 if side==1 else 8)
            self.assertEqual(m.opener_watch_frames(s,"intercept","react"),3)
            b.update(move=600,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            a.update(move=516)
            b.update(move=5,x=a["x"]+1.441*side)
            s["burnout"]=True
            self.assertGreaterEqual(m.opener_watch_frames(s,"standing_medium","react"),5)
            self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)
            b.update(move=604,move_frame=0,x=a["x"]+1.228*side)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_marisa_distant_rush_overhead_requires_cover(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=13)
        s["p2"].update(id=m.MARISA_ID,move=5,x=2.04)
        self.assertFalse(m.raw_rush_allowed(s,"rush_overhead"))
        self.assertIsNone(AssistRoute("rush_overhead",s).step(s))
        self.assertTrue(m.raw_rush_allowed(s,"rush_low"))
        covered=dict(s,fan_in_flight=True)
        route=AssistRoute("rush_overhead",covered)
        self.assertEqual(route.step(covered),("parry",))
        self.assertIsNone(route.step(s))
        self.assertIsNone(route.second_forward_frame)
        s["p2"]["move"]=335
        self.assertTrue(m.raw_rush_allowed(s,"rush_overhead"))

    def test_marisa_guard_before_walking_into_jab(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=5)
        b.update(id=m.MARISA_ID,x=1.14,move=176,blockstun=3)
        self.assertEqual(options(s,"react"),{"guard":1})
        self.assertIsNone(WalkThrow(s).step(s))
        b["blockstun"]=12
        self.assertEqual(WalkThrow(s).step(s),("right",))
        b.update(x=.75,blockstun=0)
        self.assertEqual(WalkThrow(s).step(s),("throw",))
        a.update(move=340,move_frame=28,x=-7.65)
        b.update(move=516,x=-6.90)
        self.assertEqual(options(s,"react"),{"guard":1})
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        book.observe(copy.deepcopy(s))
        s["frame"]+=1
        a.update(move=516,move_frame=0)
        book.observe(s)
        self.assertTrue(s["mai_just_rose"])
        self.assertEqual(options(s,"react"),{"guard":1})
        b.update(move=621,move_frame=1)
        self.assertEqual(options(s,"react"),{"guard":1})

    def test_marisa_guard_and_whiff_punish_windows(self):
        import mai_combat as m
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=m.MARISA_ID,x=.86)
        for move,end,total in ((604,10,25),(625,10,26),(611,26,45)):
            with self.subTest(move=move):
                s["p2"].update(move=move,move_frame=end-1,margin=total)
                self.assertEqual(options(s,"punish"),{"guard":1})
                self.assertFalse(m.safe_punish(s,"punish"))
                self.assertFalse(m.medium_punish(s))
                s["p2"]["move_frame"]=end
                self.assertIsNotNone(punish_action(s,False))
                s["p1"].update(move=176,blocked_move=move,blockstun=2)
                self.assertIsNone(punish_action(s,False))
                self.assertFalse(m.safe_punish(s,"after_block"))
                s["p1"].update(move=5,blocked_move=-1,blockstun=0)
        s["p2"].update(move=611,move_frame=16,margin=60,x=1.166)
        s["p1"].update(move=176,blocked_move=608,blockstun=2)
        self.assertEqual(options(s,"punish"),{"guard":1})
        s["p1"].update(move=5,blockstun=0)
        s["p2"].update(move_frame=44)
        self.assertIsNone(punish_action(s,False))
        s["p2"].update(move_frame=23,x=1.8,life=632)
        self.assertFalse(m.sa2_finish_window(s))
        s["p2"]["move_frame"]=26
        self.assertTrue(m.sa2_finish_window(s))

    def test_marisa_openers_wait_on_either_side_and_keep_confirmed_routes(self):
        import mai_combat as m
        for side in (1,-1):
            with self.subTest(side=side):
                s=sample()
                s["p1"].update(move=9,x=-7*side)
                s["p2"].update(id=m.MARISA_ID,x=-5.61*side,move=5,input_bits=10 if side==1 else 6)
                self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),m.INPUT_DELAY)
                self.assertEqual(m.opener_watch_frames(s,"intercept","react"),m.INPUT_DELAY)
                self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)
                s["p1"]["move"]=516
                self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),0)
                s["p2"].update(move=9,input_bits=4 if side==1 else 8)
                s["p1"]["move"]=9
                self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),0)
                s["p1"]["move"]=13
                self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),m.INPUT_DELAY)
                s["p2"].update(move=625,move_frame=0)
                self.assertEqual(options(s,"approach_check"),{"guard":1})
                self.assertIn("left" if side==1 else "right",m.recovery_guard(s))
        s=sample()
        s.update(burnout=True)
        s["p1"].update(move=125,blockstun=2,blocked_move=618)
        s["p2"].update(id=m.MARISA_ID,move=5,move_frame=0,x=1.999)
        self.assertEqual(options(s,"after_block"),{"guard":1})
        s["p2"].update(move=625,move_frame=0)
        self.assertEqual(options(s,"react"),{"guard":1})

    def test_marisa_rush_throw_needs_cover(self):
        import mai_combat as m
        s=sample()
        s["p1"]["move"]=9
        s["p2"].update(id=m.MARISA_ID,move=5,x=1.67)
        self.assertFalse(m.raw_rush_allowed(s,"rush_throw"))
        self.assertIsNone(AssistRoute("rush_throw",s).step(s))
        self.assertTrue(m.raw_rush_allowed(s,"rush_low"))
        self.assertTrue(m.raw_rush_allowed(dict(s,fan_in_flight=True),"rush_throw"))
        s["p2"].update(move=335)
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw"))
        s["p1"]["move"]=760
        s["p2"].update(move=5)
        self.assertFalse(m.raw_rush_allowed(s,"rush_throw"))
        s["p2"]["x"]=m.THROW_REACH
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw"))

    def test_manon_distant_rush_depends_on_mai_movement(self):
        from mai_combat import MANON_ID, raw_rush_allowed, opener_watch_frames
        s=sample()
        s["p2"].update(id=MANON_ID,move=5,life=8380,x=2.136)
        for move in (5,13):
            s["p1"]["move"]=move
            self.assertFalse(raw_rush_allowed(s,"rush_low"))
            self.assertFalse(raw_rush_allowed(s,"rush"))
            self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))
        s["p1"]["move"]=9
        s["p2"]["x"]=2.388
        self.assertTrue(raw_rush_allowed(s,"rush"))
        s["p1"]["move"]=480
        self.assertTrue(raw_rush_allowed(s,"rush",parry_requested=True,start_move=9))
        s["p1"].update(move=9,move_frame=6)
        s["p2"].update(move=9,move_frame=17,x=1.294)
        self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
        s["p2"]["move_frame"]=4
        self.assertEqual(opener_watch_frames(s,"intercept","react"),0)

    def test_manon_retreat_ending_before_dash_cancels_chase_and_retry(self):
        from mai_combat import MANON_ID, raw_rush_allowed
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=5,move_frame=7)
        s["p2"].update(id=MANON_ID,move=13,move_frame=8,x=1.488,life=1759)
        book.observe(s)
        route=AssistRoute("rush_low",s)
        self.assertEqual(route.step(s),("parry",))
        for age in (0,0,1,2,3):
            t=copy.deepcopy(s)
            t["frame"]+=2+age
            t["p2"].update(move=5,move_frame=age)
            book.observe(t)
            self.assertIsNone(route.step(t))
            self.assertIsNone(route.second_forward_frame)
            self.assertFalse(raw_rush_allowed(t,"rush_low"))
            self.assertTrue(raw_rush_allowed(dict(t,fan_in_flight=True),"rush_low"))
        t=copy.deepcopy(t)
        t["p2"].update(move=13,move_frame=0)
        t["frame"]+=1
        book.observe(t)
        self.assertTrue(raw_rush_allowed(t,"rush_low"))

    def test_manon_intercept_watch_and_uncovered_rush_throw(self):
        from mai_combat import MANON_ID, INPUT_DELAY, opener_watch_frames, raw_rush_allowed
        for side in (-1,1):
            for own,enemy,age,distance,wait in ((9,5,9,1.321,True),(5,9,5,1.051,True),
                                                (5,9,2,1.249,True),(9,9,4,1.344,False),
                                                (5,9,3,1.325,False)):
                s=sample()
                s["p1"]["move"]=own
                bits=(10 if side==1 else 6) if enemy==5 else (4 if side==1 else 8)
                s["p2"].update(id=MANON_ID,move=enemy,move_frame=age,x=side*distance,input_bits=bits)
                self.assertEqual(opener_watch_frames(s,"intercept","react"),INPUT_DELAY if wait else 0)
                self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p1"].update(move=760,move_frame=9)
            s["p2"].update(move=5,life=4674,x=side*.7)
            self.assertFalse(raw_rush_allowed(s,"rush_throw"))
            self.assertTrue(raw_rush_allowed(s,"rush_low"))
            self.assertIsNone(AssistRoute("rush_throw",s).step(s))
            self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_throw"))

    def test_manon_medium_punish_drive_cancel_and_throw_damage(self):
        from mai_combat import MANON_ID
        for distance,expected in ((.953,("parry",)),(.808,())):
            s=sample()
            s["p1"].update(move=178,sa=.9)
            s["p2"].update(id=MANON_ID,move=640,x=distance)
            route=AssistRoute("medium",s,"punish",recipe_picker=lambda state,key,recipes:"drc_sa1")
            route.pressed=s["frame"]
            hit=finish(s,360,0)
            hit["p1"].update(move=616,move_frame=5,margin=24,combo=1,stop=10)
            hit["p2"].update(move=213,move_frame=0,x=.6,hitstun=28)
            self.assertEqual(route.step(hit),expected)
        grab=[0,725,726,0,0,8700,2099]
        self.assertEqual(throw_result([grab,grab[:-1]+[899]],True,MANON_ID),"摔中")
        self.assertNotEqual(throw_result([grab,grab],True,MANON_ID),"摔中")

    def test_manon_low_life_free_opponent_ends_throw_approach_and_long_rush(self):
        from mai_combat import MANON_ID, RUSH_OPENERS, raw_rush_allowed, throw_open, opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=MANON_ID,move=181,move_frame=8,margin=11,blockstun=3,
                           life=694,hp=.0694,x=side*1.07)
            approach=WalkThrow(s)
            self.assertIsNotNone(approach.step(s))
            t=copy.deepcopy(s)
            t["frame"]+=4
            t["p2"].update(move=5,move_frame=11,blockstun=0,x=side*.70,input_bits=10 if side==1 else 6)
            self.assertIsNone(approach.step(t))
            self.assertFalse(throw_open(t))
            self.assertNotIn("throw",options(t,"react"))
            self.assertEqual(opener_watch_frames(t,"light","react"),3)
            self.assertTrue(throw_open(dict(t,fan_in_flight=True)))
            t["p2"]["x"]=side*1.966
            self.assertFalse(set(options(t,"react")).intersection(RUSH_OPENERS))
            self.assertTrue(raw_rush_allowed(dict(t,fan_in_flight=True),"rush_low"))
            t["p2"].update(x=side*1.77,life=5834)
            self.assertTrue(raw_rush_allowed(t,"rush_low"))

    def test_manon_prejump_and_blocked_kick_recovery_evidence(self):
        from mai_combat import MANON_ID, throw_defense_result
        active=[0,33,915]+[0]*8+[0.,4]
        end=[3,33,915]+[0]*8+[0.,7]
        self.assertEqual(throw_defense_result("jump_grab",[active,end],MANON_ID),"確認跳開指令投")
        self.assertIn("未確認",throw_defense_result("jump_grab",[active],MANON_ID))
        self.assertEqual(throw_defense_result("jump_grab",[[0,917,916]],MANON_ID),"指令投命中")
        s=sample()
        s["p1"].update(move=623,move_frame=25,margin=28)
        s["p2"].update(id=MANON_ID,move=623,move_frame=2,blocked_move=623)
        route=AssistRoute("intercept",s,"react")
        route.outcome="blocked"
        self.assertTrue(route.awaiting_block_punish(s))
        s["p1"]["move_frame"]=28
        self.assertFalse(route.awaiting_block_punish(s))

    def test_manon_command_grab_response_and_whiff_punish(self):
        from mai_combat import MANON_GRABS, MANON_ID, INPUT_DELAY, throw_response, throw_defense_result
        for side in (1,-1):
            s=sample()
            s["p1"].update(move=4)
            for move,(first,reach) in MANON_GRABS.items():
                s["p2"].update(id=MANON_ID,move=move,move_frame=0,x=side*reach,margin=60)
                self.assertEqual(options(s,"react"),{"jump_grab":1})
                self.assertEqual(inputs("jump_grab","right",s)[0][0],("up",))
                self.assertIsNone(throw_response(dict(s,p1=dict(s["p1"],move=623))))
                self.assertIsNone(throw_response(dict(s,p2=dict(s["p2"],x=side*(reach+.1)))))
                s["p2"]["move_frame"]=first-INPUT_DELAY+1
                self.assertIsNone(throw_response(s))
                s["p2"].update(x=side,move_frame=first+2)
                self.assertIsNone(punish_action(s,False))
                s["p2"]["move_frame"]+=1
                self.assertEqual(options(s,"punish"),{"heavy":1})
                self.assertIsNone(punish_action(dict(s,p1=dict(s["p1"],y=.5)),False))
        ev=[0,37,939]+[0]*8+[.5,9]
        self.assertIn("未確認",throw_defense_result("jump_grab",[ev],MANON_ID))
        self.assertEqual(throw_defense_result("jump_grab",[ev,ev[:-1]+[12]],MANON_ID),"確認跳開指令投")

    def test_manon_raw_rush_respects_wakeup_time_and_preserves_neutral_low(self):
        from mai_combat import MANON_ID, raw_rush_allowed
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=MANON_ID,move=340,move_frame=9,margin=30,length=42,x=1.733)
        self.assertFalse(raw_rush_allowed(s,"rush_low"))
        self.assertNotIn("rush_low",options(s,"react"))
        s["p2"]["margin"]=50
        self.assertTrue(raw_rush_allowed(s,"rush_low"))
        s["p2"].update(move=5,move_frame=0,life=696,x=1.885)
        self.assertFalse(raw_rush_allowed(s,"rush_overhead"))
        self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_overhead"))
        s["p2"].update(move_frame=2,life=5834,x=1.767)
        self.assertIn("rush_low",options(s,"react"))

    def test_blanka_stocked_crouch_near_mai_wall_and_short_walk_after_knees(self):
        from mai_combat import BLANKA_ID, opener_watch_frames
        for side in (1,-1):
            s=sample()
            s["p1"].update(move=9,x=-5.47*side,drive=2.31)
            s["p2"].update(id=BLANKA_ID,move=5,move_frame=18,hp=.1112,life=1112,
                           sa=3,x=-4.09*side,input_bits=10 if side==1 else 6)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p2"]["sa"]=2
            self.assertEqual(options(s,"react"),{"standing_medium":1})
            s.update(approaching=True)
            s["p1"].update(move=176,blocked_move=640)
            s["p2"].update(move=9,move_frame=2,x=-4.30*side)
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),3)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p2"].update(move=613,move_frame=0)
            self.assertNotIn("intercept",options(s,"after_block"))
            s["p2"].update(move=9,move_frame=2,x=-4.15*side)
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),0)

    def test_blanka_heavy_roll_tap_uses_measured_travel_and_available_drive(self):
        from mai_combat import BLANKA_ID
        for pose,age,previous,gap,drive in ((5,25,1.818,1.598,3.68),(9,22,1.998,1.758,2.64),
                                            (13,32,2.03,1.775,1.65),(13,32,1.907,1.652,.664)):
            with self.subTest(pose=pose,gap=gap):
                book=Notebook(":memory:")
                self.addCleanup(book.db.close)
                s=sample()
                s["p1"].update(move=pose,drive=drive)
                s["p2"].update(id=BLANKA_ID,move=873,move_frame=age-1,x=-previous)
                book.observe(s)
                t=copy.deepcopy(s)
                t["frame"]+=1
                t["p2"].update(move_frame=age,x=-gap)
                book.observe(t)
                book.observe(copy.deepcopy(t))
                self.assertEqual(options(book.last,"react"),{"timed_parry":1})
                for override in ({"burnout":True},{"read_lag_frames":1},{"blanka_roll_closing":0}):
                    self.assertNotIn("timed_parry",options(dict(t,**override),"react"))
                self.assertNotIn("timed_parry",options(dict(t,p1=dict(t["p1"],drive=.5)),"react"))

    def test_blanka_knee_to_crouch_watch_uses_observed_move_history(self):
        from mai_combat import BLANKA_ID, INPUT_DELAY, opener_watch_frames
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)

        def observe(frame, move, age, own=5, blocked=600):
            s=sample()
            s["frame"]=frame
            s["p1"].update(move=own,blocked_move=blocked)
            s["p2"].update(id=BLANKA_ID,move=move,move_frame=age,x=1.295)
            book.observe(s)
            return s

        observe(10,640,35,own=484)
        for age in (0,0,1,2):
            s=observe(13+age,5,age)
            for action,phase in (("intercept","after_block"),("medium","react")):
                self.assertEqual(opener_watch_frames(s,action,phase),INPUT_DELAY-age)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
        self.assertEqual(opener_watch_frames(observe(16,5,3),"intercept","after_block"),0)
        observe(17,640,35)
        walk=observe(18,9,0)
        self.assertEqual(opener_watch_frames(walk,"intercept","react"),0)
        stale=observe(19,5,0,own=176,blocked=640)
        self.assertEqual(opener_watch_frames(stale,"intercept","after_block"),0)

    def test_blanka_corner_poke_waits_for_walk_in_or_repeat_pressure(self):
        from mai_combat import BLANKA_ID, INPUT_DELAY, opener_watch_frames
        for side in (-1,1):
            for own,enemy,age,distance,burnout in ((176,5,0,1.330,False),(516,9,2,1.133,True)):
                s=sample()
                s.update(approaching=True,burnout=burnout)
                s["p1"].update(move=own,blocked_move=640,x=-7*side)
                s["p2"].update(id=BLANKA_ID,move=enemy,move_frame=age,x=(distance-7)*side)
                self.assertEqual(opener_watch_frames(s,"intercept","approach_check"),INPUT_DELAY)
                self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),0)
                self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
                s["p2"].update(move=609,move_frame=0)
                self.assertEqual(options(s,"react"),{"guard":1})

    def test_blanka_late_heavy_roll_before_proximity_guard(self):
        from mai_combat import BLANKA_ID, contact_parry
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=13,x=-7.65*side,drive=1.068)
            s["p2"].update(id=BLANKA_ID,move=873,move_frame=30,x=(1.805-7.65)*side)
            self.assertEqual(options(s,"react"),{"timed_parry":1})
            for change in ({"burnout":True},{"read_lag_frames":1},{"parry_lead":5}):
                self.assertIsNone(contact_parry(dict(s,**change)))
            s["p2"].update(move_frame=31,x=(1.525-7.65)*side)
            self.assertIsNone(contact_parry(s))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_manon_second_hit_with_zero_reported_hitstun_stays_in_exchange(self):
        import mai_trainer as trainer
        from mai_combat import MANON_ID
        start=sample()
        start["p1"].update(move=9)
        start["p2"].update(id=MANON_ID,move=5,move_frame=9,x=1.32)
        third=finish(start,0,1240)
        third["p1"].update(move=244,move_frame=2,margin=4,y=.10,hitstun=0)
        third["p2"].update(move=1008,move_frame=11,combo=3)
        fourth=finish(third,0,420)
        fourth["p1"].update(move=280,move_frame=0,margin=35,hitstun=5)
        fourth["p2"].update(move_frame=16,combo=4)
        recovered=copy.deepcopy(fourth)
        recovered["frame"]+=60
        recovered["p1"].update(move=340,move_frame=27,margin=30,y=0,hitstun=0)
        recovered["p2"].update(move=9,combo=0)
        keys,hotkeys,feed=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[start,start,third,third,fourth,recovered]
        hotkeys.poll.side_effect=[True]+[False]*30
        with (tempfile.TemporaryDirectory() as folder,patch.object(trainer,"ROOT",Path(folder)),
              patch.object(Notebook,"choose",return_value="intercept"),
              patch.object(trainer,"game_window",return_value=7),
              patch.object(trainer.user32,"GetForegroundWindow",return_value=7),
              patch.object(trainer,"Keyboard",return_value=keys),patch.object(trainer.time,"sleep"),
              patch.object(trainer.time,"monotonic",side_effect=[i*.22 for i in range(80)]),patch("builtins.print")):
            with self.assertRaises(StopIteration):
                trainer.train_combat({"keys":{}},hotkeys,feed)
            with closing(sqlite3.connect(Path(folder)/"mai_training.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT action,taken FROM exchanges").fetchall(),[("intercept",1660)])

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_combo_damage_stays_with_guard_through_last_two_hitstun_frames(self):
        import mai_trainer as trainer
        from mai_combat import BLANKA_ID
        start=sample()
        start["p1"].update(move=293,move_frame=6,margin=8)
        start["p2"].update(id=BLANKA_ID,move=855,move_frame=32)
        def reaction(frame,move,enemy,count,taken):
            t=finish(start,0,taken)
            t["frame"]=frame
            t["p1"].update(move=move,move_frame=29,margin=32,hitstun=2)
            t["p2"].update(move=enemy,combo=count)
            return t
        second=reaction(154,268,1004,2,1200)
        third=reaction(155,282,1004,3,1560)
        fourth=reaction(213,252,928,4,1760)
        fifth=reaction(238,252,930,5,2060)
        recovered=reaction(325,340,632,0,2060)
        recovered["p1"]["hitstun"]=0
        feed,keys,hotkeys=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[start,start,second,second,third,fourth,fifth,recovered]
        hotkeys.poll.side_effect=[True]+[False]*32
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(trainer,"ROOT",Path(folder)),
              patch.object(trainer.combat.Notebook,"choose",return_value="guard"),
              patch.object(trainer,"game_window",return_value=77),
              patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
              patch.object(trainer,"Keyboard",return_value=keys),patch.object(trainer.time,"sleep"),
              patch.object(trainer.time,"monotonic",side_effect=[i*.22 for i in range(80)]),
              patch("builtins.print")):
            with self.assertRaises(StopIteration):
                trainer.train_combat({"keys":{}},hotkeys,feed)
            with closing(sqlite3.connect(Path(folder)/"mai_training.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT action,taken FROM exchanges").fetchall(),[("guard",2060)])

    def test_blanka_crouch_into_repeat_knees_or_throw(self):
        from mai_combat import BLANKA_ID, INPUT_DELAY, opener_watch_frames, throw_response
        for side,back_bit in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(move=176,blocked_move=640)
            s["p2"].update(id=BLANKA_ID,move=5,move_frame=0,input_bits=back_bit|2,x=1.295*side)
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),INPUT_DELAY)
            s["p2"].update(move=640)
            self.assertEqual(options(s,"after_block"),{"guard":1})
            for own,distance,throw in ((9,.8000000000000007,715),(5,.9925,717)):
                s["p1"].update(move=own,blocked_move=-1)
                s["p2"].update(move=5,move_frame=7,x=side*distance)
                for action in ("intercept","medium"):
                    self.assertEqual(opener_watch_frames(s,action,"react"),INPUT_DELAY)
                    self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                s["p2"].update(move=throw,move_frame=0)
                self.assertEqual(options(s,"throw_defense"),{"break_throw":1})
                self.assertIsNone(throw_response(dict(s,p1=dict(s["p1"],hitstun=3))))
                self.assertIsNone(throw_response(dict(s,p2=dict(s["p2"],x=side*1.05))))

    def test_blanka_corner_wakeup_walk_in_and_normal_punish_windows(self):
        from mai_combat import BLANKA_ID, mai_strike_guard, opener_watch_frames, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(approaching=True,mai_just_rose=True)
            s["p1"].update(move=5,x=-7.65*side)
            s["p2"].update(id=BLANKA_ID,move=9,x=(1.259-7.65)*side,move_frame=5)
            self.assertEqual(options(s,"approach_check"),{"bait_guard":1})
            s["p2"].update(move=625,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            # The winning SA1 started against motion 17 at the same distance.
            s["p2"].update(move=17,move_frame=13)
            self.assertIn("intercept",options(s,"react"))
            self.assertEqual(opener_watch_frames(s,"intercept","react"),0)
            s["p2"].update(move=602,move_frame=1,x=(1.931-7.65)*side)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(set(recovery_guard(s)),{back,"down"})
            s["p2"]["move_frame"]=12
            self.assertIsNone(mai_strike_guard(s))

    def test_blanka_rock_crusher_guards_both_hits_and_can_punish_a_whiff(self):
        from mai_combat import BLANKA_ID, medium_punish, recovery_guard, safe_punish
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=171)
            s["p2"].update(id=BLANKA_ID,move=639,margin=42,x=side*.9)
            s["rush_path"]="rush_raw/639"
            for frame in (0,16,19,20,21):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"punish"),{"stand_guard":1})
                self.assertEqual(recovery_guard(s),(back,))
                self.assertFalse(safe_punish(s,"react"))
                self.assertFalse(medium_punish(s))
                self.assertIsNone(punish_action(s,False))
            s.pop("rush_path")
            s["p2"]["move_frame"]=22
            s["p1"]["blocked_move"]=639
            self.assertIsNone(punish_action(s,True))
            s["p1"].update(move=5,blocked_move=-1)
            self.assertEqual(punish_action(s,False),"medium")

    def test_blanka_uncovered_rush_checks_distance_and_enemy_super_before_parry(self):
        from mai_combat import BLANKA_ID, RUSH_OPENERS
        for side in (-1,1):
            for action,move,distance,super_meter in (
                    ("rush",13,2.311,.28),("rush_overhead",4,2.362,1.28),
                    ("rush_low",5,1.881,1.58),("rush_low",5,2.381,3),("rush_low",4,1.663,3)):
                s=sample()
                s["p1"].update(move=9)
                s["p2"].update(id=BLANKA_ID,move=move,x=side*distance,sa=super_meter)
                self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
                route=AssistRoute(action,s)
                self.assertIsNone(route.step(s))
                self.assertFalse(route.parry_requested)
                covered=dict(s,fan_in_flight=True)
                route=AssistRoute(action,covered)
                self.assertEqual(route.step(covered),("parry",))
                self.assertIsNone(route.step(dict(s,p1=dict(s["p1"],move=480))))
            s["p2"].update(move=5,x=side*1.638,sa=1.8)
            self.assertIn("rush_low",options(s,"react"))

    def test_blanka_wakeup_against_retreat_and_low_kick_at_extended_range(self):
        from mai_combat import BLANKA_ID, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=BLANKA_ID,move=13,move_frame=8,x=side*1.216)
            s["mai_just_rose"]=True
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p2"].update(move=611,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["mai_just_rose"]=False
            s["p1"].update(move=177)
            s["p2"].update(move=625,x=side*1.856)
            for frame in (2,7,9):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"after_block"),{"guard":1})
                self.assertEqual(set(recovery_guard(s)),{back,"down"})

    def test_blanka_slide_and_wakeup_low_keep_down_held(self):
        from mai_combat import BLANKA_ID, mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=340,move_frame=28,margin=30)
            s["p2"].update(id=BLANKA_ID,move=17,x=.8*side)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            for move,distance,last_active in ((622,.8,5),(646,2.97,22)):
                s["p2"].update(move=move,x=distance*side)
                for frame in (0,last_active):
                    s["p2"]["move_frame"]=frame
                    self.assertEqual(options(s,"react"),{"guard":1})
                    self.assertEqual(set(recovery_guard(s)),{back,"down"})
                s["p2"]["move_frame"]+=1
                self.assertIsNone(mai_strike_guard(s))

    def test_blanka_knees_wait_through_gap_and_allow_whiff_recovery(self):
        from mai_combat import BLANKA_ID, medium_punish, safe_punish
        s=sample()
        s["p1"].update(move=158,blocked_move=640)
        s["p2"].update(id=BLANKA_ID,move=640,margin=38,x=1.112)
        for frame in (8,10,16,18,19):
            s["p2"]["move_frame"]=frame
            self.assertEqual(options(s,"punish"),{"guard":1})
            self.assertIsNone(punish_action(s,False))
            self.assertFalse(safe_punish(s,"react"))
            self.assertFalse(medium_punish(s))
        s["p2"]["move_frame"]=20
        self.assertIsNone(punish_action(s,True))
        s["p1"].update(move=5,blocked_move=-1)
        self.assertEqual(punish_action(s,False),"intercept")

    def test_blanka_heavy_roll_parry_uses_proximity_guard_and_drive(self):
        from mai_combat import BLANKA_ID, contact_parry
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5,x=-7.6*side,drive=1.31)
            s["p2"].update(id=BLANKA_ID,move=873,move_frame=6,x=-5.4*side)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            for pose,frame in ((171,20),(150,22)):
                s["p1"].update(move=pose,move_frame=0)
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"timed_parry":1})
            for change in ({"burnout":True},{"read_lag_frames":1}):
                self.assertIsNone(contact_parry(dict(s,**change)))
            s["p1"]["drive"]=.31
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            s["p1"].update(move_frame=3,drive=1.31)
            self.assertIsNone(contact_parry(s))

    def test_blanka_rush_throw_requires_cover_from_long_range(self):
        from mai_combat import BLANKA_ID
        s=sample()
        s["p1"].update(move=5,drive=3.04)
        s["p2"].update(id=BLANKA_ID,move=5,x=2.38)
        self.assertNotIn("rush_throw",options(s,"react"))
        self.assertIsNone(AssistRoute("rush_throw",s).step(s))
        for t in (dict(s,fan_in_flight=True),dict(s,p2=dict(s["p2"],move=340,move_frame=0,margin=32))):
            self.assertEqual(AssistRoute("rush_throw",t).step(t),("parry",))

    def test_blanka_tip_kick_filters_drive_cancel_on_contact(self):
        from mai_combat import BLANKA_ID
        for distance,stun,allow_drive in ((1.214,20,False),(.908,20,True),(1.214,24,True)):
            s=sample()
            s["p1"].update(move=5,sa=0)
            s["p2"].update(id=BLANKA_ID,move=5,x=1.349)
            t=finish(s,500,0)
            t["p1"].update(move=623,combo=1)
            t["p2"].update(move=209,x=distance,hitstun=stun)
            for use_picker in (True,False):
                candidates=[]
                def pick(sample,context,choices):
                    candidates.extend(choices)
                    return "drive" if "drive" in choices else "light_ryu"
                route=AssistRoute("intercept",s,recipe_picker=pick if use_picker else None)
                self.assertEqual(route.step(s),("down","medium"))
                route.step(t)
                self.assertEqual(route.branch=="drive",allow_drive)
                if use_picker:
                    self.assertEqual("drc_no_sa" in candidates,allow_drive)

    def test_cammy_close_wakeup_keeps_guard_and_releases_after_input_delay(self):
        from mai_combat import CAMMY_ID, INPUT_DELAY
        for side in (-1,1):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(move=340,move_frame=28,margin=30)
            s["p2"].update(id=CAMMY_ID,move=13,x=side*.906,life=641)
            book.observe(s)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            risen=copy.deepcopy(s)
            risen["frame"]+=2
            risen["p1"].update(move=5,move_frame=0,sa=1.12)
            book.observe(risen)
            book.observe(risen)
            self.assertEqual(options(risen,"react"),{"bait_guard":1})
            for move,expected in ((600,"guard"),(715,"break_throw")):
                threat=dict(risen,p2=dict(risen["p2"],move=move,move_frame=1))
                self.assertEqual(options(threat,"react"),{expected:1})
            later=dict(risen,frame=risen["frame"]+INPUT_DELAY)
            book.observe(later)
            self.assertFalse(later["mai_just_rose"])
            self.assertNotEqual(options(later,"react"),{"bait_guard":1})

    def test_cammy_throw_reach_and_throw_protection(self):
        from mai_combat import CAMMY_ID
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=CAMMY_ID,move=715,move_frame=1)
        for side in (-1,1):
            for distance in (.915,.96):
                s["p2"]["x"]=side*distance
                s["p1"]["throw_invuln"]=0
                self.assertEqual(options(s,"react"),{"break_throw":1})
                s["p1"]["throw_invuln"]=4
                self.assertFalse(throw_window(s))
            s["p2"]["x"]=side*.99
            s["p1"]["throw_invuln"]=0
            self.assertFalse(throw_window(s))

    def test_cammy_neutral_starters_wait_for_actual_attack(self):
        from mai_combat import CAMMY_ID, INPUT_DELAY, opener_watch_frames
        for side,block in ((1,10),(-1,6)):
            for action,phase,own,enemy,age,distance,reply in (
                    ("light","react",5,5,17,.70,647),("intercept","react",9,5,1,1.325,618),
                    ("heavy","approach_check",9,5,2,1.382,618),("intercept","after_block",177,9,24,1.211,609)):
                s=sample()
                s.update(approaching=enemy==9)
                s["p1"].update(move=own,move_frame=age)
                s["p2"].update(id=CAMMY_ID,move=enemy,move_frame=8,input_bits=block,x=side*distance)
                self.assertEqual(opener_watch_frames(s,action,phase),INPUT_DELAY)
                self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                s["p2"].update(move=reply,move_frame=0)
                s["known_normal"]=True
                self.assertNotIn(action,options(s,"react"))

    def test_cammy_approaching_heavy_punch_preserves_guard_when_parry_is_late(self):
        from mai_combat import CAMMY_ID, contact_parry, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(known_normal=True,approaching=True,parry_lead=3)
            s["p1"].update(move=5)
            s["p2"].update(id=CAMMY_ID,move=606,move_frame=0,x=side*1.752)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertIn(back,recovery_guard(s))
            s["p2"].update(move_frame=4,x=side*1.377)
            self.assertEqual(options(s,"react"),{"timed_parry":1})
            s["read_lag_frames"]=1
            self.assertIsNone(contact_parry(s))
            s["read_lag_frames"]=0
            s["p2"]["move_frame"]=5
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_cammy_midrange_rush_checks_before_spending_parry(self):
        from mai_combat import CAMMY_ID, RUSH_OPENERS
        for side,back_bit in ((1,8),(-1,4)):
            for own,enemy,age,distance in ((5,13,0,1.473),(9,13,0,1.54),(5,13,8,1.945),(5,5,7,1.688)):
                with self.subTest(side=side,own=own,enemy=enemy,age=age):
                    s=sample()
                    s["p1"].update(move=own)
                    s["p2"].update(id=CAMMY_ID,move=enemy,move_frame=age,x=side*distance,
                                   input_bits=(back_bit|2) if enemy==5 else back_bit)
                    self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
                    for action in RUSH_OPENERS:
                        route=AssistRoute(action,s)
                        self.assertIsNone(route.step(s))
                        self.assertFalse(route.parry_requested)
                    covered=dict(s,fan_in_flight=True)
                    self.assertEqual(AssistRoute("rush_low",covered).step(covered),("parry",))
            s["p2"].update(move=5,move_frame=0)
            self.assertIn("rush_low",options(s,"react"))

    def test_cammy_checks_fresh_backwalk_before_close_intercept(self):
        from mai_combat import CAMMY_ID, INPUT_DELAY, opener_watch_frames
        for side in (-1,1):
            s=sample()
            s.update(approaching=True)
            s["p1"].update(move=13,move_frame=0)
            s["p2"].update(id=CAMMY_ID,move=9,move_frame=9,x=side*1.02)
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),INPUT_DELAY)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p2"].update(move=647,move_frame=0,x=side*.969)
            s["known_normal"]=True
            self.assertNotIn("intercept",options(s,"after_block"))
            self.assertIsNone(AssistRoute("intercept",s,"after_block").step(s))

    def test_cammy_2mk_keeps_down_held_until_recovery(self):
        from mai_combat import CAMMY_ID, mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=623,move_frame=25)
            s["p2"].update(id=CAMMY_ID,move=632,x=side*1.517)
            for frame in range(10):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(set(recovery_guard(s)),{back,"down"})
            s["p2"]["move_frame"]=10
            self.assertIsNone(mai_strike_guard(s))

    def test_cammy_intercept_depends_on_mais_movement_and_crouch_age(self):
        from mai_combat import CAMMY_ID, INPUT_DELAY, opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=CAMMY_ID,move=9,x=side*1.198)
            s["approaching"]=True
            for distance,age in ((1.198,0),(.736,16)):
                s["p2"].update(x=side*distance,move_frame=age)
                self.assertNotIn("intercept",options(s,"react"))
                self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p1"]["move"]=13
            s["p2"].update(x=side*1.223,move_frame=2)
            self.assertIn("intercept",options(s,"react"))
            s["approaching"]=False
            s["p1"]["move"]=5
            s["p2"].update(move=5,x=side*.877,move_frame=0)
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),INPUT_DELAY)
            s["p2"].update(move=628)
            self.assertEqual(options(s,"after_block"),{"guard":1})

    def test_cammy_walking_into_raw_overhead(self):
        from mai_combat import CAMMY_ID
        for side,toward in ((1,"right"),(-1,"left")):
            s=sample()
            s["p1"].update(move=9)
            s["p2"].update(id=CAMMY_ID,move=5,x=side*1.996)
            route=AssistRoute("rush_overhead",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["frame"]+=6
            s["p1"]["move"]=480
            s["p2"].update(move=9,x=side*1.88)
            self.assertIsNone(route.step(s))
            s["frame"]+=22
            s["p1"].update(move=760,move_frame=12)
            s["p2"]["x"]=side*1.01
            self.assertIsNone(route.step(s))
            self.assertIsNone(route.pressed)
            self.assertEqual(route.step(dict(s,fan_in_flight=True)),(toward,"medium"))

    def test_cammy_reverses_retreat_before_second_rush_tap(self):
        from mai_combat import CAMMY_ID
        s=sample()
        s["p1"].update(move=4)
        s["p2"].update(id=CAMMY_ID,move=13,x=1.75)
        route=AssistRoute("rush_low",copy.deepcopy(s))
        self.assertEqual(route.step(s),("parry",))
        s["frame"]+=4
        s["p1"]["move"]=489
        self.assertEqual(route.step(s),("right","parry"))
        s["frame"]+=3
        self.assertEqual(route.step(s),("parry",))
        s["frame"]+=3
        s["p2"]["move"]=9
        self.assertIsNone(route.step(s))
        self.assertFalse(route.awaiting_rush_input(s))
        self.assertEqual(route.step(dict(s,fan_in_flight=True)),("right","parry"))
        self.assertTrue(route.awaiting_rush_input(s))
        self.assertFalse(route.awaiting_rush_input(dict(s,frame=s["frame"]+5)))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_interrupted_rush_tracks_buffered_dash_and_damage(self):
        import mai_trainer as trainer
        from mai_combat import CAMMY_ID
        s=sample()
        s["p1"].update(move=4)
        s["p2"].update(id=CAMMY_ID,move=13,x=1.75)
        def tick(frame,mai,cammy,damage=0):
            t=copy.deepcopy(s)
            t["frame"]+=frame
            t["p1"].update(move=mai,move_frame=0,margin=36,life=10000-damage,lost=damage)
            t["p2"].update(move=cammy,move_frame=0)
            return t
        parry=tick(4,489,13)
        release=tick(7,489,13)
        second=tick(11,489,13)
        threat=tick(12,489,612)
        dash=tick(14,760,612)
        hit=tick(29,205,612,840)
        recovered=tick(50,5,5,840)
        feed,keys,hotkeys=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[s,s,parry,parry,release,release,second,second,threat,dash,hit,recovered]
        hotkeys.poll.side_effect=[True]+[False]*32
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(trainer,"ROOT",Path(folder)),
              patch.object(trainer.combat.Notebook,"choose",return_value="rush_low"),
              patch.object(trainer,"game_window",return_value=77),
              patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
              patch.object(trainer,"Keyboard",return_value=keys),
              patch.object(trainer.time,"sleep"),
              patch.object(trainer.time,"monotonic",side_effect=[i*.008 for i in range(100)]),
              patch("builtins.print")):
            with self.assertRaises(StopIteration):
                trainer.train_combat({"keys":{}},hotkeys,feed)
            with closing(sqlite3.connect(Path(folder)/"mai_training.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT action,taken,outcome FROM exchanges e JOIN combo_routes c "
                                            "ON c.exchange_id=e.id").fetchall(),
                                 [("rush_low",840,"rush_no_attack")])

    def test_cammy_far_rush_keeps_walking_start_and_rechecks_cover(self):
        from mai_combat import CAMMY_ID, RUSH_OPENERS, raw_rush_allowed
        for side,toward in ((1,"right"),(-1,"left")):
            s=sample()
            s["p1"].update(move=5,drive=3.18)
            s["p2"].update(id=CAMMY_ID,move=5,move_frame=9,x=side*2.28)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            self.assertIsNone(AssistRoute("rush_low",s).step(s))
            covered=dict(s,fan_in_flight=True)
            route=AssistRoute("rush_low",covered)
            self.assertEqual(route.step(covered),("parry",))
            parrying=dict(s,p1=dict(s["p1"],move=489))
            self.assertIsNone(route.step(parrying))

            s["p1"].update(move=9,drive=2.84)
            s["p2"].update(move_frame=1,x=side*2.167)
            self.assertIn("rush_low",options(s,"react"))
            route=AssistRoute("rush_low",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["frame"]+=3
            s["p1"].update(move=480,drive=2.34)
            self.assertEqual(route.step(s),(toward,"parry"))
            s["frame"]+=20
            s["p1"].update(move=760,move_frame=16)
            s["p2"]["x"]=side*1.1
            self.assertEqual(route.step(s),("down","medium"))
            s["p1"]["move"]=5
            self.assertTrue(raw_rush_allowed(s,"rush_low"))

    def test_cammy_rechecks_slow_midrange_buttons_before_committing(self):
        from mai_combat import CAMMY_ID, opener_watch_frames
        for side in (-1,1):
            for action,phase,own_move,enemy_move,distance,attack in (
                    ("heavy","approach_check",5,9,1.387,628),
                    ("standing_medium","react",5,5,1.443,609)):
                s=sample()
                s.update(approaching=enemy_move==9)
                s["p1"].update(move=own_move,x=-side*7.3)
                s["p2"].update(id=CAMMY_ID,move=enemy_move,x=side*(distance-7.3))
                self.assertEqual(opener_watch_frames(s,action,phase),3)
                self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                if action=="standing_medium":
                    walk=dict(s,p1=dict(s["p1"],move=9))
                    self.assertEqual(opener_watch_frames(walk,action,phase),0)
                s["p2"].update(move=attack,move_frame=0)
                s["known_normal"]=True
                self.assertEqual(options(s,phase),{"guard":1})
                self.assertIsNone(AssistRoute(action,s,phase).step(s))

    def test_cammy_crouching_light_kick_blocks_low_through_last_active_frame(self):
        from mai_combat import CAMMY_ID, mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=9)
            s["p2"].update(id=CAMMY_ID,move=628,x=side*1.617)
            s["known_normal"]=True
            for frame in (0,1,4,6):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(set(recovery_guard(s)),{back,"down"})
            s["p2"]["move_frame"]=7
            self.assertIsNone(mai_strike_guard(s))

    def test_delayed_tech_skips_knockdown_at_selection_and_throw_pulse(self):
        from mai_combat import LUKE_ID, delayed_tech_allowed
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=LUKE_ID,move=5)
        self.assertTrue(delayed_tech_allowed(s))
        for motion,frame,invuln in ((330,0,0),(340,6,3),(340,29,0)):
            s["p2"].update(move=motion,move_frame=frame,margin=30,throw_invuln=invuln)
            self.assertNotIn("tech",options(s,"react"))
            self.assertFalse(delayed_tech_allowed(s))
        s["p2"].update(move=715,move_frame=0,throw_invuln=0)
        self.assertEqual(options(s,"throw_defense"),{"break_throw":1})

    def test_luke_crossing_jump_rechecks_horizontal_travel_and_facing(self):
        from mai_combat import LUKE_ID, recovery_guard
        for side in (-1,1):
            for distance,action in ((.684,"stand_guard"),(1.141,"anti_air")):
                book=Notebook(":memory:")
                with closing(book.db):
                    s=sample()
                    s["p1"].update(id=28,move=13,x=side*.14)
                    s["p2"].update(id=LUKE_ID,move=37,move_frame=0,x=side*(distance+.2))
                    book.observe(s)
                    jump=copy.deepcopy(s)
                    jump["frame"]+=4
                    jump["p1"]["x"]=0
                    jump["p2"].update(move_frame=4,x=side*distance,y=.796)
                    book.observe(jump)
                    self.assertAlmostEqual(jump["air_advance_per_frame"],.05)
                    self.assertEqual(options(jump,"react"),{action:1})
                    duplicate=copy.deepcopy(jump)
                    book.observe(duplicate)
                    self.assertEqual(options(duplicate,"react"),{action:1})
                    crossed=copy.deepcopy(jump)
                    crossed["frame"]+=1
                    crossed["p2"]["x"]=-side*.1
                    book.observe(crossed)
                    self.assertIsNone(crossed["air_advance_per_frame"])
                    self.assertEqual(recovery_guard(crossed),("right" if side==1 else "left",))

    def test_luke_midrange_walk_and_crouch_recheck_before_intercept(self):
        from mai_combat import LUKE_ID, opener_watch_frames
        for side,back in ((1,8),(-1,4)):
            for neutral,frame,distance,attack in ((9,5,1.318,623),(5,6,1.176,634)):
                s=sample()
                s.update(approaching=neutral==9)
                s["p1"].update(move=neutral)
                s["p2"].update(id=LUKE_ID,move=neutral,move_frame=frame,x=side*distance,
                               input_bits=(12-back) if neutral==9 else (back|2))
                self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
                for phase in ("punish","startup_check"):
                    self.assertEqual(opener_watch_frames(s,"intercept",phase),0)
                s["p2"].update(move=attack,move_frame=0)
                s["known_normal"]=True
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertIsNone(AssistRoute("intercept",s).step(s))

    def test_luke_rush_low_stays_crouched_and_ends_at_recovery(self):
        from mai_combat import LUKE_ID, mai_strike_guard, recovery_guard, rush_check
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(rush_path="rush_raw/629",rush_to_contact=30,known_normal=True)
            s["p1"].update(move=4)
            s["p2"].update(id=LUKE_ID,move=629,x=1.666*side)
            for frame in (0,1,4,6):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,s["rush_path"]),{"guard":1})
                self.assertEqual(set(recovery_guard(s)),{back,"down"})
            s["p2"]["move_frame"]=7
            self.assertIsNone(mai_strike_guard(s))
            s.update(rush_path="rush_raw",rush_closing=.13,burnout=True)
            s["p2"].update(move=740,move_frame=13,x=1.763*side)
            self.assertIsNone(rush_check(s))

    def test_luke_rush_rechecks_cover_and_budgets_throw_before_parry(self):
        from mai_combat import LUKE_ID, RUSH_OPENERS, raw_rush_allowed
        for side,back in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(move=5,drive=3.15)
            s["p2"].update(id=LUKE_ID,move=5,move_frame=0,input_bits=back|2,x=1.691*side)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            route=AssistRoute("rush_throw",copy.deepcopy(s))
            self.assertIsNone(route.step(s))
            self.assertEqual(route.step(dict(s,fan_in_flight=True)),("parry",))
            s["p1"].update(move=489,drive=2.63)
            self.assertIsNone(route.step(s))
            s["p1"].update(move=5,drive=3.04)
            s["p2"].update(move=340,move_frame=9,margin=30,x=1.733*side)
            self.assertFalse(raw_rush_allowed(s,"rush_throw"))
            self.assertFalse(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_throw"))
            self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))
            s["p1"]["drive"]=4
            s["p2"]["margin"]=60
            self.assertTrue(raw_rush_allowed(s,"rush_throw"))

    def test_dee_jay_slicer_block_respects_distance_and_facing(self):
        from mai_combat import DEE_JAY_ID
        for side,enemy_back in ((1,8),(-1,4)):
            s=sample()
            s.update(approaching=True)
            s["p1"].update(move=5,blocked_move=991)
            s["p2"].update(id=DEE_JAY_ID,move=5,move_frame=3,x=side*1.257,input_bits=enemy_back|2)
            self.assertEqual(options(s,"after_block"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s,"after_block").step(s))
            self.assertIn("intercept",options(s,"react"))
            s["p2"]["x"]=side*.825
            self.assertIn("intercept",options(s,"after_block"))
            self.assertEqual(AssistRoute("intercept",s,"after_block").step(s),("down","medium"))

    def test_scaled_kick_budgets_sa1_at_the_medium_cancel_or_corner_juggle(self):
        for gap,x,sa,damage,offer in ((.927,2.6,.8609,300,False),(.927,2.6,.875,300,True),
                                      (.927,-5.35,.79,300,True),(.927,2.6,.79,600,True)):
            s=sample()
            s["p1"].update(x=x-gap if x>0 else x+gap,move=5,flames=0)
            s["p2"].update(x=x)
            pick=Mock(return_value="light_ryu")
            route=AssistRoute("intercept",s,"punish",recipe_picker=pick)
            hit=finish(s,damage,0)
            hit["p1"].update(move=623,combo=1,sa=sa)
            route.choose_recipe(hit)
            self.assertEqual("drc_sa1" in pick.call_args.args[2],offer)

    def test_old_scaled_kick_samples_keep_reserve_and_proven_kill(self):
        from mai_combat import distinguish_scaled_kick, recipe_context
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"practice.db"
            s=sample()
            s["p1"].update(move=623,drive=4.26,sa=.305)
            ctx=recipe_context(623,.985,4.62,5,4.26,.305,1,"punish")
            scaled=distinguish_scaled_kick(ctx,300)
            with closing(Notebook(path).db) as db:
                for i,(starter,recipe,extra) in enumerate(((300,"drive",671),(300,"drive",671),
                        (300,"stock_medium",440),(600,"stock_medium",880),(300,"stock_medium",440))):
                    db.execute("insert into combo_routes values(?,?,?,?)",(i,"confirmed",5,starter+extra))
                    db.execute("insert into recipe_attempts values(?,?,?,?,0)",(i,ctx,recipe,extra))
                db.commit()
            book=Notebook(path)
            with closing(book.db):
                self.assertEqual(list(book.recipe_damage[ctx,"stock_medium"]),[880])
                self.assertEqual(list(book.recipe_damage[scaled,"stock_medium"]),[440,440])
                self.assertEqual(distinguish_scaled_kick(scaled,300),scaled)
                pool=["drive","stock_medium"]
                self.assertEqual(book.pick_recipe(s,scaled,pool),"stock_medium")
                s["p2"]["life"]=650
                self.assertEqual(book.pick_recipe(s,scaled,pool),"drive")
                s["p2"]["life"]=420
                self.assertEqual(book.pick_recipe(s,scaled,pool),"stock_medium")

    def test_dee_jay_jus_cool_guards_both_sides_and_releases_on_recovery(self):
        from mai_combat import DEE_JAY_ID, mai_strike_guard, medium_punish, recovery_guard, safe_punish
        for side,back in ((1,"left"),(-1,"right")):
            for move,end,stance,keys in ((994,27,"stand_guard",(back,)),(991,14,"guard",(back,"down"))):
                s=sample()
                s["p1"].update(move=5)
                s["p2"].update(id=DEE_JAY_ID,move=move,margin=end+18,x=side*2.67)
                for frame in (0,end-1):
                    s["p2"]["move_frame"]=frame
                    self.assertEqual(options(s,"react"),{stance:1})
                    self.assertEqual(recovery_guard(s),keys)
                    self.assertIsNone(punish_action(s,False))
                s["p2"].update(move_frame=end,x=side*.8)
                self.assertIsNone(mai_strike_guard(s))
                self.assertIsNotNone(punish_action(s,False))
                s["recent_block"]=True
                s["p1"]["blocked_move"]=move
                self.assertIsNone(punish_action(s,True))
                self.assertFalse(medium_punish(s))
                self.assertFalse(safe_punish(s,"after_block"))

    def test_dee_jay_watches_neutral_buttons_without_delaying_punishes(self):
        from mai_combat import DEE_JAY_ID, opener_watch_frames
        for side in (-1,1):
            for action,own,enemy,mf,dist,approach,wait,next_enemy in (
                    ("standing_medium",9,5,27,1.416,False,7,617),
                    ("intercept",5,9,11,1.265,True,3,609),
                    ("intercept",5,5,0,.929,True,3,626)):
                s=sample()
                s.update(approaching=approach)
                s["p1"].update(move=own)
                s["p2"].update(id=DEE_JAY_ID,move=enemy,move_frame=mf,x=side*dist)
                self.assertEqual(opener_watch_frames(s,action,"react"),wait)
                self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                self.assertEqual(opener_watch_frames(dict(s,fan_in_flight=True),action,"react"),0)
                s["p2"].update(move=next_enemy,move_frame=0)
                self.assertNotIn(action,options(s,"react"))
                self.assertIsNone(AssistRoute(action,s).step(s))

    def test_dee_jay_rush_needs_cover_or_time_to_reach_wakeup(self):
        from mai_combat import DEE_JAY_ID, RUSH_OPENERS, raw_rush_allowed
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=9)
            s["p2"].update(id=DEE_JAY_ID,move=5,move_frame=31,x=side*2.28)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            for action in RUSH_OPENERS:
                self.assertIsNone(AssistRoute(action,s).step(s))
                covered=dict(s,fan_in_flight=True)
                self.assertEqual(AssistRoute(action,covered).step(covered),("parry",))
            s["p2"].update(move=340,move_frame=8,margin=30,x=side*1.592)
            self.assertFalse(raw_rush_allowed(s,"rush_throw"))
            s["p2"]["margin"]=46
            route=AssistRoute("rush_low",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["p1"]["move"]=489
            s["p2"]["move_frame"]=25
            self.assertIn("parry",route.step(s))
            s["p2"].update(move=5,x=side*1.2)
            self.assertIsNone(route.step(s))
            self.assertTrue(raw_rush_allowed(s,"rush_low"))

    def test_akuma_walk_in_rechecks_before_buffering_2mk(self):
        from mai_combat import AKUMA_ID, opener_watch_frames
        for side in (-1,1):
            s=sample()
            s.update(approaching=True)
            s["p1"].update(move=5)
            s["p2"].update(id=AKUMA_ID,move=9,move_frame=7,x=side*1.335)
            self.assertIn("intercept",options(s,"after_block"))
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),4)
            for phase in ("punish","rush_raw","input_check"):
                self.assertEqual(opener_watch_frames(s,"intercept",phase),0)
            s["p2"].update(move=614,move_frame=0,x=side*1.323)
            self.assertEqual(options(s,"after_block"),{"guard":1})
            s["p2"].update(move=5,move_frame=4,x=side*1.024)
            self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
            s["p2"]["move_frame"]=9
            self.assertEqual(opener_watch_frames(s,"intercept","react"),0)

    def test_akuma_wakeup_rush_throw_range_and_drive_budget(self):
        from mai_combat import AKUMA_ID, RUSH_OPENERS, raw_rush_allowed
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5,drive=2.516)
            s["p2"].update(id=AKUMA_ID,move=340,move_frame=7,margin=30,x=side*1.592)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            self.assertIsNone(AssistRoute("rush_low",s).step(s))
            s["p1"]["drive"]=3.562
            self.assertNotIn("rush_throw",options(s,"react"))
            self.assertIn("rush_low",options(s,"react"))
            self.assertIsNone(AssistRoute("rush_throw",s).step(s))
            s["p2"]["x"]=side*1.0
            self.assertTrue(raw_rush_allowed(s,"rush_throw"))

    def test_buffered_dash_keeps_its_followup_as_parry_drains_drive(self):
        from mai_combat import AKUMA_ID
        for side,toward in ((1,"right"),(-1,"left")):
            s=sample()
            s["p1"].update(move=5,drive=2.56)
            s["p2"].update(id=AKUMA_ID,move=340,margin=30,move_frame=7,x=side*1.592)
            route=AssistRoute("rush_low",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["p1"].update(move=489,drive=2.036)
            for dt,drive,keys in ((5,2.036,(toward,"parry")),(8,2.026,("parry",)),
                                  (12,2.006,(toward,"parry")),(14,1.996,(toward,"parry"))):
                s["frame"]=route.start["frame"]+dt
                s["p1"]["drive"]=drive
                self.assertEqual(route.step(s),keys)
            s["p1"].update(move=760,move_frame=15,drive=1.496)
            s["p2"].update(move_frame=27,x=side*1.187)
            s["frame"]+=16
            self.assertEqual(route.step(s),("down","medium"))

    def test_akuma_parry_leaves_drive_for_one_more_block(self):
        from mai_combat import AKUMA_ID, contact_parry
        s=sample()
        s.update(known_normal=True)
        s["p1"].update(move=5,drive=.695)
        s["p2"].update(id=AKUMA_ID,move=614,move_frame=3)
        self.assertIsNone(contact_parry(s))
        s["p1"]["drive"]=1.147
        self.assertEqual(contact_parry(s),"timed_parry")

    def test_akuma_skull_splitter_stand_blocks_both_hits_including_rush(self):
        from mai_combat import AKUMA_ID, mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            for path,distance in ((None,1.57),("rush_raw/661",1.925)):
                s=sample()
                s.update(rush_path=path,known_normal=True)
                s["p1"].update(id=28,move=9)
                s["p2"].update(id=AKUMA_ID,move=661,x=side*distance,margin=42)
                for frame in range(24):
                    s["p2"]["move_frame"]=frame
                    self.assertEqual(options(s,path or "react"),{"stand_guard":1})
                    self.assertEqual(recovery_guard(s),(back,))
                    self.assertIsNone(punish_action(s,False))
                s["p2"]["move_frame"]=24
                self.assertIsNone(mai_strike_guard(s))

    def test_akuma_uncovered_rush_and_tip_range_intercept(self):
        from mai_combat import AKUMA_ID, RUSH_OPENERS, raw_rush_allowed
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=AKUMA_ID,move=13,move_frame=0,x=side*1.481)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"after_block")))
            for action in RUSH_OPENERS:
                self.assertIsNone(AssistRoute(action,s).step(s))
                self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),action))
            s["p2"].update(move=340,move_frame=0,margin=26)
            self.assertTrue(raw_rush_allowed(s,"rush_low"))
            s["p1"]["move"]=9
            s["p2"].update(move=5,move_frame=7,x=side*1.34,input_bits=10 if side==1 else 6)
            self.assertNotIn("intercept",options(s,"react"))
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p2"].update(move=614,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_akuma_ground_hadoken_after_landing_contact_and_timeout(self):
        from mai_combat import AKUMA_ID, fan_setup
        for contact in (True,False):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=AKUMA_ID,x=4.15)
            for tick,move,mf in ((0,900,0),(8,906,0),(15,906,7),(53,9,14),(69,9,30),(89,5,19)):
                s=copy.deepcopy(s)
                s["frame"]=100+tick
                s["p1"]["move"]=41 if tick==53 else 5
                s["p2"].update(move=move,move_frame=mf)
                if tick==69 and contact:
                    s["p1"]["blocks"]+=1
                book.observe(s)
                expected=tick<89 and (tick<69 or not contact)
                self.assertEqual(s["akuma_fire_guard"],expected)
                if expected:
                    self.assertEqual(options(s,"react"),{"bait_guard":1})
                    self.assertFalse(fan_setup(s))
        # An interrupted startup never released a projectile.
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=AKUMA_ID,move=906,move_frame=2,x=3.2)
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        book.observe(s)
        later=dict(s,frame=s["frame"]+1,p2=dict(s["p2"],move=205,move_frame=0,hitstun=15))
        book.observe(later)
        self.assertFalse(later["akuma_fire_guard"])

    def test_guile_rush_low_rechecks_crouch_block_at_button_range(self):
        from mai_combat import GUILE_ID
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=GUILE_ID,move=5,move_frame=22,x=side*2.375)
            close=dict(s,p1=dict(s["p1"],move=760,move_frame=21),
                       p2=dict(s["p2"],move=4,move_frame=12,x=side*1.19,input_bits=10 if side==1 else 6))
            route=AssistRoute("rush_low",s)
            self.assertIsNone(route.step(close))
            self.assertIsNone(route.pressed)
            for ready in (dict(close,fan_in_flight=True),
                          dict(close,p2=dict(close["p2"],blockstun=6)),
                          dict(close,p2=dict(close["p2"],move_frame=4)),
                          dict(close,p2=dict(close["p2"],move=5,move_frame=0))):
                self.assertEqual(AssistRoute("rush_low",s).step(ready),("down","medium"))

    def test_guile_stop_chasing_before_jab_range(self):
        from mai_combat import GUILE_ID, guile_retreat_watch, standing_medium_window, mai_strike_guard
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=GUILE_ID,move=13,move_frame=11,x=side*1.429,input_bits=8 if side==1 else 4)
            self.assertFalse(standing_medium_window(s))
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p2"]["x"]=side*1.534
            self.assertNotIn("walk",options(s,"react"))
            self.assertFalse(guile_retreat_watch(dict(s,fan_in_flight=True)))
            s["p2"]["x"]=side*1.9
            self.assertFalse(guile_retreat_watch(s))
            s["p1"]["move"]=9
            s["p2"].update(move=621,move_frame=0,x=side*1.496)
            s["read_lag_frames"]=1
            self.assertEqual(mai_strike_guard(s),"guard")
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_guile_timed_parry_leaves_drive_for_a_boom(self):
        from mai_combat import GUILE_ID, contact_parry
        s=sample()
        s.update(known_normal=True,parry_lead=3)
        s["p1"].update(id=28,move=157,drive=.771)
        s["p2"].update(id=GUILE_ID,move=656,move_frame=5,x=1.487)
        self.assertIsNone(contact_parry(s))
        self.assertEqual(options(s,"react"),{"guard":1})
        s["p1"]["drive"]=1.1
        self.assertEqual(contact_parry(s),"timed_parry")

    def test_guile_neutral_poke_and_wakeup_throw(self):
        from mai_combat import GUILE_ID, opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=GUILE_ID,move=5,move_frame=1,x=side*1.12,
                           input_bits=10 if side==1 else 6)
            s["approaching"]=True
            self.assertNotIn("intercept",options(s,"react"))
            s["p2"].update(move=9,x=side*1.02)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p2"].update(move=13,x=side*1.32)
            self.assertGreaterEqual(opener_watch_frames(s,"intercept","react"),3)
            s["p2"].update(move=340,move_frame=8,margin=45,x=side*.70)
            self.assertNotIn("tech",options(s,"react"))
            self.assertNotIn("throw",options(s,"react"))
            s["p2"].update(move=700,move_frame=0)
            self.assertEqual(options(s,"react"),{"break_throw":1})

    def test_guile_paid_parry_rush_can_follow_walking_but_yields_to_strikes(self):
        from mai_combat import GUILE_ID, opener_watch_frames
        s=sample()
        s["p1"].update(id=28,move=5,drive=4.1)
        s["p2"].update(id=GUILE_ID,move=5,move_frame=16,x=1.85,input_bits=10)
        self.assertGreaterEqual(opener_watch_frames(s,"rush_low","react"),3)
        route=AssistRoute("rush_low",s)
        self.assertEqual(route.step(s),("parry",))
        walking=dict(s,frame=s["frame"]+4,p1=dict(s["p1"],move=480,drive=3.6),
                     p2=dict(s["p2"],move=13,move_frame=0,input_bits=8))
        self.assertIsNone(AssistRoute("rush_low",walking).step(walking))
        self.assertEqual(route.step(walking),("right","parry"))
        self.assertIsNone(route.step(dict(walking,pending_input=True)))
        self.assertIsNone(route.step(dict(walking,p2=dict(walking["p2"],move=626))))
        self.assertIsNone(route.step(dict(walking,guile_boom_guard=True)))

    def test_mai_throw_against_guile_counts_damage_on_release(self):
        from mai_combat import GUILE_ID
        log=[[0,715,5,6,0,10000,10000],[4,725,726,6,0,10000,10000],
             [114,725,351,6,0,10000,8800]]
        self.assertEqual(throw_result(log,True,GUILE_ID),"摔中")
        self.assertNotEqual(throw_result(log,True,7),"摔中")
        log[-1][6]=10000
        self.assertNotEqual(throw_result(log,True,GUILE_ID),"摔中")

    def test_guile_normal_throw_startup_and_catch(self):
        from mai_combat import GUILE_ID, opener_watch_frames, throw_response, throw_defense_result
        for side in (-1,1):
            for start,caught,held in ((700,705,706),(701,709,710)):
                s=sample()
                s.update(approaching=True)
                s["p1"].update(id=28,move=5)
                s["p2"].update(id=GUILE_ID,move=9,x=side*1.04)
                self.assertGreater(opener_watch_frames(s,"intercept","react"),4)
                s["p2"].update(move=start,move_frame=0,x=side*.974)
                self.assertEqual(options(s,"react"),{"break_throw":1})
                s["p2"]["x"]=side*1.4
                self.assertIsNone(throw_response(s))
                s["p1"]["move"]=held
                s["p2"]["move"]=caught
                self.assertEqual(options(s,"react"),{"break_throw":1})
                events=[[0,held,caught,0,0,1200],[1,held,caught,0,0,0]]
                self.assertEqual(throw_defense_result("break_throw",events,GUILE_ID),"普通投命中")
                s["p2"]["move_frame"]=12
                self.assertIsNone(throw_response(s))

    def test_guile_fast_jab_and_landing_are_not_slow_punish_windows(self):
        from mai_combat import GUILE_ID, mai_strike_guard, rush_check, safe_punish
        s=sample()
        s["p1"].update(id=28,move=13)
        s["p2"].update(id=GUILE_ID,move=649,move_frame=27,margin=60,x=.784)
        for move in (649,651):
            s["p2"]["move"]=move
            self.assertIsNone(punish_action(s,False))
            self.assertFalse(safe_punish(s,"react"))
            self.assertNotIn("medium",options(s,"punish"))
        s.update(rush_path="rush_raw",rush_closing=.16)
        s["p2"].update(move=731,move_frame=13,x=1.682)
        self.assertIsNone(rush_check(s))
        self.assertEqual(options(s,"rush_raw"),{"guard":1})
        s.update(rush_path="rush_raw/621",rush_to_contact=15,known_normal=True)
        s["p2"].update(move=621,move_frame=1,x=1.47)
        self.assertIsNone(rush_check(s))
        self.assertEqual(mai_strike_guard(s),"guard")

    def test_guile_uncovered_rush_requires_a_settled_target_and_meter(self):
        from mai_combat import GUILE_ID, raw_rush_allowed
        s=sample()
        s["p1"].update(id=28,move=4,drive=4.53)
        s["p2"].update(id=GUILE_ID,move=5,move_frame=15,x=2.32)
        self.assertTrue(raw_rush_allowed(s,"rush_low"))
        self.assertFalse(raw_rush_allowed(s,"rush"))
        self.assertFalse(raw_rush_allowed(s,"rush_throw"))
        for drive,move,age in ((4.53,4,15),(4.53,5,4),(2.81,5,17)):
            s["p1"]["drive"]=drive
            s["p2"].update(move=move,move_frame=age)
            self.assertFalse(raw_rush_allowed(s,"rush_low"))
            self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))

    def test_guile_projectile_keeps_travelling_after_recovery(self):
        from mai_combat import GUILE_ID, fan_setup
        for move,last in ((901,110),(956,125),(958,72),(960,60)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=GUILE_ID,move=move,move_frame=9,x=4.8)
            for age,enemy in ((9,move),(40,5),(last,5),(last+1,5)):
                s=copy.deepcopy(s)
                s["frame"]=100+age
                s["p2"].update(move=enemy,move_frame=age if enemy==move else 15)
                book.observe(s)
                self.assertEqual(s["guile_boom_guard"],age<=last)
                if age<=last:
                    self.assertEqual(options(s,"react"),{"bait_guard":1})
                    self.assertFalse(fan_setup(s))
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=GUILE_ID,move=958,move_frame=9,x=4.8)
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        book.observe(s)
        for age in (30,34,37):
            s=copy.deepcopy(s)
            s["frame"]=10+age
            s["p2"].update(move=5,move_frame=1)
            if age==30:
                s["p1"]["blocks"]+=1
            book.observe(s)
            self.assertEqual(s["guile_boom_guard"],age<=36)

    def test_guile_rush_overhead_requires_cover_at_start_and_before_attack(self):
        from mai_combat import GUILE_ID, raw_rush_allowed
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=9)
            s["p2"].update(id=GUILE_ID,move=5,move_frame=13,x=side*2.31,input_bits=10)
            self.assertNotIn("rush_overhead",options(s,"react"))
            self.assertIsNone(AssistRoute("rush_overhead",s).step(s))
            self.assertIn("rush_low",options(s,"react"))
            for b in (dict(s["p2"],blockstun=8),dict(s["p2"],hitstun=8),
                      dict(s["p2"],move=340,move_frame=1,margin=20)):
                self.assertTrue(raw_rush_allowed(dict(s,p2=b),"rush_overhead"))
            covered=dict(s,fan_in_flight=True)
            self.assertTrue(raw_rush_allowed(covered,"rush_overhead"))
            route=AssistRoute("rush_overhead",covered)
            self.assertIsNotNone(route.step(covered))
            close=dict(s,p1=dict(s["p1"],move=760,move_frame=8),p2=dict(s["p2"],x=side*.95))
            self.assertIsNone(route.step(close))
            self.assertIsNone(route.pressed)
            self.assertIn("medium",AssistRoute("rush_overhead",covered).step(dict(close,fan_in_flight=True)))

    def test_guile_crouching_mp_is_seen_before_neutral_intercept(self):
        from mai_combat import GUILE_ID, opener_watch_frames
        for side in (-1,1):
            back=8 if side==1 else 4
            for move,age,distance,phase in ((8,0,.897,"react"),(5,7,1.348,"react"),(9,14,1.194,"after_block")):
                s=sample()
                s["p1"].update(id=28,move=9)
                s["p2"].update(id=GUILE_ID,move=move,move_frame=age,x=side*distance,input_bits=back|2)
                self.assertGreaterEqual(opener_watch_frames(s,"intercept",phase),2)
                s["p2"].update(move=626,move_frame=0)
                s["known_normal"]=True
                self.assertEqual(options(s,phase),{"guard":1})
                self.assertIsNone(AssistRoute("intercept",s,phase).step(s))
            s["p2"].update(move=5,move_frame=16,x=side*1.349)
            self.assertNotIn("intercept",options(s,"react"))
            self.assertIn("walk",options(s,"react"))
            s["p2"].update(move=4,move_frame=10,x=side*1.308)
            self.assertEqual(opener_watch_frames(s,"intercept","react"),0)
            self.assertIn("intercept",options(s,"react"))

    def test_guile_drake_fang_guard_and_recovery_punish(self):
        from mai_combat import GUILE_ID, mai_strike_guard, recovery_guard, safe_punish
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=157,blocked_move=637)
            s["p2"].update(id=GUILE_ID,move=637,move_frame=6,x=side*1.4)
            self.assertEqual(mai_strike_guard(s),"guard")
            s["p2"].update(move=639,margin=43)
            for frame in (9,16,18,19,21):
                s["p2"]["move_frame"]=frame
                self.assertIsNone(punish_action(s,False))
                self.assertFalse(safe_punish(s,"react"))
                self.assertEqual(options(s,"punish"),{"stand_guard":1})
                self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=22
            self.assertEqual(punish_action(s,False),"heavy")
            s["p1"].update(move=174,blocked_move=639,blockstun=3)
            s["p2"].update(x=side*.8)
            s["recent_block"]=True
            self.assertEqual(punish_action(s,True),"quick_punish")
            s["p2"]["x"]=side*1.4
            self.assertIsNone(punish_action(s,True))

    def test_jp_guard_covers_backdash_release_until_last_active_frame(self):
        from mai_combat import mai_strike_guard, recovery_guard
        for move,start,end,distance in ((616,0,10,1.226),(900,9,21,1.417),
                                        (901,10,26,1.65),(902,11,42,1.79)):
            for side,back in ((1,"left"),(-1,"right")):
                s=sample()
                s["p1"].update(id=28,move=9)
                s["p2"].update(id=7,move=move,x=side*distance)
                for frame in range(start,end):
                    s["p2"]["move_frame"]=frame
                    self.assertEqual(mai_strike_guard(s),"guard")
                    self.assertEqual(recovery_guard(s),(back,"down"))
                for frame,reach,stun in ((end,distance,0),(start,3,0),(start,distance,4)):
                    s["p2"].update(move_frame=frame,x=side*reach,hitstun=stun)
                    self.assertIsNone(mai_strike_guard(s))

    def test_jp_midrange_rush_after_wakeup_requires_cover(self):
        from mai_combat import RUSH_OPENERS, raw_rush_allowed
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=9)
        s["p2"].update(id=7,move=340,move_frame=2,x=2.217)
        book.observe(s)
        self.assertTrue(raw_rush_allowed(s,"rush_low"))
        for frame,move,mf in ((30,344,26),(35,5,1),(49,9,3),(50,9,4)):
            s=copy.deepcopy(s)
            s["frame"]=frame
            s["p2"].update(move=move,move_frame=mf)
            book.observe(s)
            if move==344:
                continue
            self.assertEqual(raw_rush_allowed(s,"rush_low"),frame>=50)
            if frame<50:
                self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
                self.assertIsNone(AssistRoute("rush_low",s).step(s))
                self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))

    def test_jp_far_heavy_triglav_parry_timing_and_drive_floor(self):
        from mai_combat import contact_parry
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,drive=1.05)
            s["p2"].update(id=7,move=958,move_frame=18,x=side*4.9)
            self.assertEqual(options(s,"react"),{"timed_parry":1})
            for overrides in ({"burnout":True},{"jp_ghost_pending":True},{"jp_spike_in":7},
                              {"read_lag_frames":2}):
                self.assertIsNone(contact_parry(dict(s,**overrides)))
            for field,value in (("drive",.50),("drive",2.5),("blockstun",3),("hitstun",4)):
                self.assertIsNone(contact_parry(dict(s,p1=dict(s["p1"],**{field:value}))))
            for frame,distance in ((14,4.9),(21,4.9),(18,2)):
                s["p2"].update(move_frame=frame,x=side*distance)
                self.assertIsNone(contact_parry(s))

    def test_jp_super_checks_fan_recovery_even_at_full_screen(self):
        from mai_combat import FAN_ACTIONS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=5,move_frame=18,x=side*4.9,sa=2.99)
            self.assertIn("held_fan",options(s,"fan_setup"))
            cast=FanCast("held_fan")
            self.assertEqual(cast.step(s),())
            s["p2"]["sa"]=3
            s["frame"]+=2
            self.assertIsNone(cast.step(s))
            self.assertIsNone(cast.sent)
            self.assertTrue(set(FAN_ACTIONS).isdisjoint(options(s,"react")))
            s["p2"].update(move=340,move_frame=2,margin=38)
            choices=options(s,"fan_setup")
            self.assertIn("fan",choices)
            self.assertNotIn("held_fan",choices)
            s["p2"]["margin"]=72
            self.assertIn("held_fan",options(s,"fan_setup"))

    def test_jp_close_crouch_jab_and_standing_poke(self):
        from mai_combat import opener_watch_frames
        for side,back in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,move=9,move_frame=8)
            s["p2"].update(id=7,move=5,move_frame=1,x=side*.90,input_bits=back|2)
            self.assertEqual(opener_watch_frames(s,"intercept","react"),7)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p2"]["move_frame"]=8
            self.assertNotIn("intercept",options(s,"react"))
            self.assertIsNone(AssistRoute("intercept",s,"react").step(s))
            s["p2"]["x"]=side*.75
            self.assertIn("throw",options(s,"react"))
            s["p2"].update(move=613,move_frame=1,x=side*1.07)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["p2"].update(move=5,move_frame=2,x=side*1.44)
            self.assertEqual(opener_watch_frames(s,"standing_medium","react"),7)
            s["p2"]["move_frame"]=9
            self.assertNotIn("standing_medium",options(s,"react"))
            s["p2"]["input_bits"]=2
            self.assertIn("standing_medium",options(s,"react"))

    def test_jp_fan_before_blockstun_ends(self):
        from mai_combat import FAN_ACTIONS, fan_setup
        s=sample()
        s["p1"].update(id=28,move=9)
        s["p2"].update(id=7,move=175,x=4.44,move_frame=12,blockstun=3)
        self.assertFalse(fan_setup(s))
        self.assertTrue(set(FAN_ACTIONS).isdisjoint(options(s,"react")))
        for action in FAN_ACTIONS:
            self.assertIsNone(FanCast(action).step(s))
        s["p2"]["blockstun"]=30
        self.assertEqual(set(options(s,"fan_setup")).intersection(FAN_ACTIONS),{"od_fan"})
        cast=FanCast("od_fan")
        self.assertEqual(cast.step(s),())
        s["frame"]+=2
        s["p2"]["blockstun"]=3
        self.assertIsNone(cast.step(s))
        self.assertIsNone(cast.sent)
        s["p2"].update(move=5,blockstun=0,sa=2)
        self.assertIn("fan",options(s,"fan_setup"))

    def test_jp_embrace_jump_waits_for_travel_and_recovery(self):
        from mai_combat import throw_response
        for move in (1010,1016):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=move,move_frame=17,x=2.01)
            self.assertEqual(options(s,"react"),{"jump_grab":1})
            s["p1"].update(move=482,move_frame=15,margin=33)
            self.assertIsNone(throw_response(s))
            s["p1"]["margin"]=20
            self.assertEqual(throw_response(s),"jump_grab")
            self.assertGreater(inputs("jump_grab","right",s)[0][1],5)
            s["p1"].update(move=5)
            s["p2"].update(move_frame=0,x=4.9)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["p2"]["move_frame"]=36
            self.assertEqual(throw_response(s),"jump_grab")
            s["p1"]["y"]=.5
            self.assertIsNone(throw_response(s))

    def test_jp_rush_and_mutual_walk_do_not_commit_early(self):
        from mai_combat import RUSH_OPENERS, opener_watch_frames
        for side,forward,back in ((1,8,4),(-1,4,8)):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=5,move_frame=0,x=side*1.85)
            self.assertEqual(opener_watch_frames(s,"rush_low","react"),6)
            s["p2"].update(move=13,move_frame=1)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            s["approaching"]=True
            s["p1"].update(move=9,input_bits=forward)
            s["p2"].update(move=9,move_frame=14,input_bits=back,x=side*1.193)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s,"react").step(s))
            s["p1"]["move"]=5
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),4)
            s["p2"].update(move=618,move_frame=0,x=side*1.00)
            self.assertEqual(options(s,"after_block"),{"guard":1})

    def test_jp_neutral_checks_wait_for_fast_buttons(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            for action,distance,move,attack in (
                    ("intercept",1.33,17,600),("intercept",1.32,9,600),
                    ("intercept",1.05,4,600),("standing_medium",1.39,13,606)):
                with self.subTest(action=action,move=move,side=side):
                    s=sample()
                    s["p1"].update(id=28,move=5)
                    s["p2"].update(id=7,move=move,move_frame=5,x=side*distance)
                    self.assertEqual(opener_watch_frames(s,action,"react"),4)
                    self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                    self.assertEqual(opener_watch_frames(dict(s,fan_in_flight=True),action,"react"),0)
                    s["p2"].update(move=attack,move_frame=0,margin=22)
                    self.assertEqual(options(s,"react"),{"guard":1})
                    self.assertIsNone(AssistRoute(action,s,"react").step(s))
        s=sample()
        s["p1"].update(id=28,move=9,move_frame=8)
        s["p2"].update(id=7,move=5,move_frame=13,x=1.372)
        self.assertEqual(opener_watch_frames(s,"standing_medium","react"),0)
        self.assertIn("standing_medium",options(s,"react"))

    def test_jp_blocked_low_poke_spacing_on_both_sides(self):
        from mai_combat import poke_window
        for side,back in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=5,move_frame=7,x=side*1.24,input_bits=back|2)
            self.assertEqual(set(options(s,"react")),{"walk","bait_guard"})
            self.assertFalse(poke_window(s,"after_block"))
            self.assertIsNone(AssistRoute("intercept",s,"react").step(s))
            s["p2"]["move_frame"]=4
            self.assertIn("intercept",options(s,"react"))
            s["p2"].update(move_frame=20,input_bits=2)
            self.assertIn("intercept",options(s,"react"))

    def test_jp_uncovered_rush_checks_retreat_and_conversion_meter(self):
        from mai_combat import RUSH_OPENERS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=9)
            s["p2"].update(id=7,move=5,x=side*2.13)
            self.assertIn("rush_low",options(s,"react"))
            route=AssistRoute("rush_low",s)
            self.assertEqual(route.step(s),("parry",))
            # A retreat starting while Mai is in parry cancels the dash input.
            parry=dict(s,p1=dict(s["p1"],move=480,drive=5.5))
            self.assertIsNotNone(route.step(parry))
            retreat=dict(parry,p2=dict(s["p2"],move=13,x=side*1.86))
            self.assertIsNone(route.step(retreat))
            for move,drive,distance in ((13,5.48,1.86),(5,2.566,2.21)):
                risky=dict(s,p1=dict(s["p1"],drive=drive),
                           p2=dict(s["p2"],move=move,x=side*distance))
                self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(risky,"react")))
                self.assertIsNone(AssistRoute("rush_low",risky).step(risky))
                self.assertIn("rush_low",options(dict(risky,fan_in_flight=True),"react"))

    def test_jp_back_throw_can_be_seen_before_grab_animation(self):
        from mai_combat import throw_response
        s=sample()
        s["p1"].update(id=28,move=760,move_frame=22)
        s["p2"].update(id=7,move=716,move_frame=0,x=.801)
        self.assertEqual(throw_response(s),"break_throw")
        self.assertEqual(options(s,"react"),{"break_throw":1})
        s["p2"]["x"]=1.1
        self.assertIsNone(throw_response(s))

    def test_jp_departure_guard_windows_and_fan_commitment(self):
        from mai_combat import fan_setup
        for cast,first,last in ((917,150,159),(920,110,149)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["frame"]=100
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=cast,move_frame=0,x=4.9,sa=2)
            book.observe(s)
            for age in (first-65,first-18,first-8,first+9,last,last+1):
                s=copy.deepcopy(s)
                s["frame"]=100+age
                s["p2"].update(move=5,move_frame=12)
                book.observe(s)
                self.assertEqual(fan_setup(s),age<first-60 or age>last)
                if first-8<=age<=last:
                    self.assertEqual(options(s,"react"),{"guard":1})
                if age==first-18:
                    self.assertIsNone(FanCast("double_fan").step(s))
                if age>last:
                    self.assertNotIn("jp_spike_in",s)

    def test_jp_departure_clears_on_hit_manual_followup_and_round_change(self):
        for hit,move,new_round in ((True,205,0),(False,947,0),(False,5,1)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=916,move_frame=4,x=4.9)
            book.observe(s)
            self.assertEqual(s["jp_spike_in"],146)
            s=finish(s,500 if hit else 0,0)
            s["p2"]["move"]=move
            s["round"]+=new_round
            book.observe(s)
            self.assertNotIn("jp_spike_in",s)

    def test_jp_checks_uncovered_midrange_rush_throw(self):
        for side in (-1,1):
            for distance,life in ((1.944,10000),(2.223,316)):
                with self.subTest(side=side,distance=distance):
                    s=sample()
                    s["p1"].update(id=28,move=5)
                    s["p2"].update(id=7,move=5,x=side*distance,life=life,hp=life/10000)
                    choices=options(s,"react")
                    self.assertNotIn("rush_throw",choices)
                    self.assertIn("rush_low",choices)
                    self.assertIsNone(AssistRoute("rush_throw",s).step(s))
                    covered=dict(s,fan_in_flight=True)
                    self.assertIn("rush_throw",options(covered,"react"))
                    route=AssistRoute("rush_throw",covered)
                    self.assertEqual(route.step(covered),("parry",))
                    # Cover expires during parry. A shorter current gap does
                    # not make the original uncovered approach safe to start.
                    parry=dict(s,p1=dict(s["p1"],move=480),p2=dict(s["p2"],x=side*1.30))
                    self.assertIsNone(route.step(parry))

    def test_jp_covered_rush_throw_rechecks_range_during_dash(self):
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=7,move=340,move_frame=1,margin=40,x=2.1)
        self.assertIn("rush_throw",options(s,"react"))
        route=AssistRoute("rush_throw",s)
        self.assertEqual(route.step(s),("parry",))
        dash=dict(s,frame=s["frame"]+18,p1=dict(s["p1"],move=760,move_frame=9))
        self.assertEqual(route.step(dash),("right",))
        awake=dict(dash,p2=dict(s["p2"],move=5,x=1.8))
        self.assertIsNone(route.step(awake))
        self.assertIsNone(route.pressed)
        # In a separate approach JP wakes up inside throw range.
        close_route=AssistRoute("rush_throw",s)
        self.assertEqual(close_route.step(s),("parry",))
        self.assertEqual(close_route.step(dict(awake,p2=dict(awake["p2"],x=.72))),("throw",))

    def test_jp_torbalan_guard_direction_on_wakeup_and_after_release(self):
        from mai_combat import forward, jp_torbalan_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            for startup,cast,stance in ((972,975,"stand_guard"),(973,976,"guard")):
                with self.subTest(side=side,cast=cast):
                    book=Notebook(":memory:")
                    self.addCleanup(book.db.close)
                    s=sample()
                    s["p1"].update(id=28,move=340)
                    s["p2"].update(id=7,x=side*4.9)
                    expected={back} if stance=="stand_guard" else {back,"down"}
                    for frame,move,mf in ((50,startup,0),(51,cast,1),(99,cast,49),(102,5,2)):
                        s=copy.deepcopy(s)
                        s["frame"]=frame
                        s["p2"].update(move=move,move_frame=mf)
                        book.observe(s)
                        self.assertEqual(options(s,book.context(s)[0]),{stance:1})
                        self.assertEqual(set(inputs(stance,forward(s),s)[0][0]),expected)
                        self.assertEqual(set(recovery_guard(s)),expected)
                    s=copy.deepcopy(s)
                    s["frame"]+=1
                    s["p1"].update(blocks=1,blocked_move=cast)
                    book.observe(s)
                    self.assertIsNone(jp_torbalan_guard(s))

    def test_jp_torbalan_guard_expires_on_interrupt_timeout_or_new_round(self):
        from mai_combat import jp_torbalan_guard
        for advance,new_round in ((1,False),(90,False),(35,True)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=7,move=975,move_frame=2,x=4.9)
            book.observe(s)
            s=copy.deepcopy(s)
            s["frame"]+=advance
            s["round"]+=int(new_round)
            s["p2"].update(move=5,move_frame=0)
            book.observe(s)
            self.assertIsNone(jp_torbalan_guard(s))

    def test_jp_malice_and_uncovered_fan_spacing(self):
        from mai_combat import fan_setup, mai_strike_guard
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=7,move=640,move_frame=8,x=2.164)
        self.assertEqual(options(s,"react"),{"guard":1})
        s["p2"]["move_frame"]=18
        self.assertIsNone(mai_strike_guard(s))
        s["p2"].update(move=5,move_frame=12,x=4.9,sa=2)
        self.assertTrue(fan_setup(s))
        cast=FanCast("held_fan")
        self.assertEqual(cast.step(s),())
        s["frame"]+=2
        s["p2"]["x"]=3.437
        self.assertFalse(fan_setup(s))
        self.assertIsNone(cast.step(s))
        self.assertIsNone(cast.sent)
        s["p2"].update(move=340,move_frame=10,margin=50,x=2.8)
        self.assertTrue(fan_setup(s))

    def test_ryu_rush_overhead_and_low_use_the_correct_guard_on_both_sides(self):
        from mai_combat import mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(rush_path="rush_raw/660")
            s["p1"].update(move=5)
            s["p2"].update(id=1,move=660,x=side*2.19)
            for frame in (1,19,20,22):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,s["rush_path"]),{"stand_guard":1})
                self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=1
            self.assertEqual(options(dict(s,rush_path=None),"react"),{"stand_guard":1})
            s["p2"]["move_frame"]=23
            self.assertIsNone(mai_strike_guard(s))
            s.update(rush_path=None,known_normal=True)
            s["p2"].update(move=640,move_frame=0,x=side*1.029)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_ryu_uncovered_rush_at_any_life_and_closeout_walk_in(self):
        from mai_combat import RUSH_OPENERS, opener_watch_frames, raw_rush_allowed
        s=sample()
        s["p1"].update(move=9,life=3270)
        s["p2"].update(id=1,move=13,x=1.567,life=246)
        self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
        covered=dict(s,fan_in_flight=True)
        r=AssistRoute("rush_low",covered)
        self.assertEqual(r.step(covered),("parry",))
        self.assertIsNone(r.step(s))
        s["p2"].update(move=9,x=1.076)
        s["approaching"]=True
        self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
        self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
        s["p2"].update(life=6740,move=5,x=2.24)
        for action in RUSH_OPENERS:
            self.assertFalse(raw_rush_allowed(s,action))
        s["p2"]["x"]=1.30
        self.assertTrue(raw_rush_allowed(s,"rush_low"))
        self.assertFalse(raw_rush_allowed(s,"rush_low",start_gap=2.24))
        s["p2"]["x"]=2.24
        s["p2"].update(move=340,move_frame=0)
        self.assertTrue(raw_rush_allowed(s,"rush_overhead"))

    def test_ryu_walk_in_at_tip_range_rechecks_before_mai_buffers_2mk(self):
        from mai_combat import opener_watch_frames
        s=sample()
        s.update(approaching=True)
        s["p1"].update(move=5,life=2490)
        s["p2"].update(id=1,move=9,move_frame=5,life=7880,x=1.299)
        self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
        self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
        s["p2"]["move_frame"]=10
        self.assertEqual(opener_watch_frames(s,"intercept","react"),0)
        s.update(known_normal=True)
        s["p2"].update(move=640,move_frame=0,x=1.334)
        self.assertEqual(options(s,"react"),{"guard":1})

    def test_ryu_crouching_light_kick_on_mai_wakeup(self):
        from mai_combat import mai_strike_guard, recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(known_normal=True)
            s["p1"].update(move=340,move_frame=27,margin=30,sa=.468)
            s["p2"].update(id=1,move=635,move_frame=0,x=side*.7)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"]["move_frame"]=5
            self.assertEqual(mai_strike_guard(s),"guard")
            s["p2"]["move_frame"]=6
            self.assertIsNone(mai_strike_guard(s))

    def test_ryu_funded_wakeup_and_grounded_od_shoryuken_recovery(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=5,life=5555)
        s["p2"].update(id=1,move=344,move_frame=28,margin=30,drive=2.69,life=986)
        book.observe(s)
        self.assertEqual(options(s,"react"),{"bait_guard":1})
        self.assertNotEqual(options(dict(s,opponent_burnout=True),"react"),{"bait_guard":1})
        dp=finish(s,0,0)
        dp["p2"].update(move=936,move_frame=7)
        book.observe(dp)
        self.assertEqual(options(dp,book.context(dp)[0]),{"guard":1})
        self.assertIsNone(punish_action(dp,True))
        landing=finish(dp,0,0)
        landing["p2"].update(move=941,move_frame=0,margin=15,x=1.15)
        book.observe(landing)
        self.assertEqual(book.context(landing),("punish",941))
        self.assertEqual(options(landing,"punish"),{"heavy":1})
        self.assertEqual(AssistRoute("heavy",landing,"punish").step(landing),("assist","heavy"))
        landing["p2"]["move_frame"]=14
        self.assertIsNone(punish_action(landing,False))
        landing["p2"].update(move_frame=0,x=2.1)
        self.assertIsNone(punish_action(landing,False))

    def test_dhalsim_light_yoga_fire_after_recovery(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=8,move=901,move_frame=3,x=4.1)
        book.observe(s)
        self.assertFalse(s["dhalsim_fire_guard"])
        s=copy.deepcopy(s)
        s["frame"]+=12
        s["p2"]["move_frame"]=15
        book.observe(s)
        release=s
        s=copy.deepcopy(s)
        s["frame"]+=63
        s["p2"].update(move=9,move_frame=28)
        book.observe(s)
        self.assertEqual(options(s,"react"),{"bait_guard":1})
        s=finish(s,0,600)
        book.observe(s)
        self.assertFalse(s["dhalsim_fire_guard"])
        cast=copy.deepcopy(release)
        cast["frame"]=s["frame"]+10
        book.observe(cast)
        late=copy.deepcopy(cast)
        late["frame"]+=100
        late["p2"].update(move=5)
        book.observe(late)
        self.assertFalse(late["dhalsim_fire_guard"])

    def test_dhalsim_rush_agile_kick_blocks_low(self):
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s.update(rush_path="rush_raw/618",known_normal=True)
            s["p1"].update(move=5)
            s["p2"].update(id=8,move=618,x=side*1.36,move_frame=0)
            self.assertEqual(options(s,s["rush_path"]),{"guard":1})
            self.assertEqual(inputs("guard","right" if side==1 else "left",s)[0][0],(back,"down"))

    def test_dhalsim_teleport_guard_tracks_actual_side_on_reappearance(self):
        from mai_combat import forward, recovery_guard
        for side,back,cross in ((1,"left","right"),(-1,"right","left")):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=8,move=1036,x=side*4.3,y=.5,move_frame=1)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=11
            self.assertEqual(inputs("stand_guard",forward(s),s)[0][0],(cross,))
            s["p2"].update(move_frame=14,x=-side*.6)
            self.assertEqual(recovery_guard(s),(cross,))
            s["p2"]["x"]=side*.6
            self.assertEqual(recovery_guard(s),(back,))

    def test_dhalsim_jump_interrupts_ground_opener(self):
        from mai_combat import opener_watch_frames
        s=sample()
        s["p1"].update(move=9)
        s["p2"].update(id=8,move=13,move_frame=10,x=1.339)
        self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
        for jump in (35,38):
            s["p2"].update(move=jump,move_frame=0)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
        s["p2"].update(y=.7,move_frame=6)
        self.assertEqual(options(s,"react"),{"anti_air":1})

    def test_dhalsim_long_normals_interrupt_movement_on_both_sides(self):
        from mai_combat import mai_strike_guard, recovery_guard
        for side, back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=9)
            for move, frame, distance in ((606,5,3.01),(606,7,2.51),(616,16,3.29)):
                s["p2"].update(id=8,move=move,move_frame=frame,x=side*distance)
                self.assertTrue(ground_threat(s,"react"))
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"].update(move=606,move_frame=14)
            self.assertIsNone(mai_strike_guard(s))
            s["p2"].update(move_frame=5,x=side*3.5)
            self.assertIsNone(mai_strike_guard(s))
            s.update(known_normal=True)
            s["p2"].update(move_frame=8,x=side*2.3)
            self.assertEqual(options(s,"react"),{"timed_parry":1})

    def test_dhalsim_throw_startup_and_first_frames_of_connected_throw(self):
        from mai_combat import throw_defense_result
        for starter, distance, mai, enemy in ((715,.90,722,721),(719,.70,732,731)):
            s=sample()
            s["p1"].update(move=5,throw_invuln=2)
            s["p2"].update(id=8,move=starter,move_frame=0,x=distance)
            self.assertEqual(options(s,"react"),{"break_throw":1})
            s["p2"]["x"]=1.2
            self.assertFalse(throw_window(s))
            s["p1"]["move"],s["p2"]["move"]=mai,enemy
            self.assertTrue(throw_window(s))
            s["p2"]["move_frame"]=9
            self.assertFalse(throw_window(s))
            events=[[0,mai,enemy,0,0,10000],[1,mai,enemy,0,0,9400]]
            self.assertEqual(throw_defense_result("break_throw",events,8),"普通投命中")

    def test_dhalsim_raw_rush_rechecks_cover_before_dash(self):
        from mai_combat import RUSH_OPENERS
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=8,move=9,x=1.51)
        self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
        covered=dict(s,fan_in_flight=True)
        route=AssistRoute("rush_low",covered)
        self.assertEqual(route.step(covered),("parry",))
        s["p1"]["move"]=480
        self.assertIsNone(route.step(s))
        s["p1"]["move"]=5
        s["p2"].update(move=340,move_frame=2,margin=30)
        self.assertEqual(AssistRoute("rush_low",s).step(s),("parry",))

    def test_dhalsim_parry_keeps_confirm_through_freeze_and_checks_reach(self):
        from mai_combat import parry_punish
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=8,move=615,x=1.13,move_frame=11,margin=30)
        book.observe(s)
        s=finish(s,0,0)
        s["p1"].update(move=487,stop=1,perfect_contact=True)
        for _ in range(8):
            s=finish(s,0,0)
            book.observe(s)
            self.assertEqual(s["parried_move"],615)
            self.assertIsNone(parry_punish(s))
        s=finish(s,0,0)
        s["p1"].update(move=171,stop=0,perfect_contact=False)
        s["p2"]["move_frame"]=14
        book.observe(s)
        self.assertEqual(book.context(s),("parry_punish",615))
        self.assertEqual(AssistRoute("intercept",s,"parry_punish").step(s),("down","medium"))
        s["p2"]["x"]=2.35
        self.assertIsNone(parry_punish(s))
        s=finish(s,0,0)
        s["p2"].update(move=5,x=.8)
        book.observe(s)
        self.assertIsNone(s["parried_move"])

    def test_viper_throw_distance_and_connected_tech(self):
        from mai_combat import throw_response
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=30,move=715,move_frame=0,x=.991*side)
            self.assertEqual(options(s,"react"),{"break_throw":1})
            s["p2"]["x"]=1.05*side
            self.assertIsNone(throw_response(s))
            s["p1"]["move"],s["p2"]["move"]=726,725
            self.assertEqual(throw_response(s),"break_throw")
            s["p2"]["move_frame"]=9
            self.assertIsNone(throw_response(s))

    def test_viper_checks_throw_before_dash_but_keeps_short_throw_and_low(self):
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(id=30,move=5,x=2.04)
        self.assertNotIn("rush_throw",options(s,"react"))
        self.assertIn("rush_low",options(s,"react"))
        covered=dict(s,fan_in_flight=True)
        route=AssistRoute("rush_throw",covered)
        self.assertEqual(route.step(covered),("parry",))
        s["p1"]["move"]=480
        self.assertIsNone(route.step(s))
        s["p1"]["move"]=5
        s["p2"]["x"]=1.79
        self.assertIn("rush_throw",options(s,"react"))
        s["p2"]["move"]=13
        self.assertNotIn("rush_throw",options(s,"react"))
        self.assertIn("rush_low",options(s,"react"))

    def test_viper_walk_into_standing_kick_yields_poke_then_releases_guard(self):
        from mai_combat import opener_watch_frames, mai_strike_guard
        for action, gap, move in (("intercept",1.2,9),("standing_medium",1.434,5)):
            s=sample()
            s.update(approaching=action=="intercept",known_normal=True)
            s["p1"].update(move=9)
            s["p2"].update(id=30,move=move,move_frame=2,x=gap)
            self.assertEqual(opener_watch_frames(s,action,"react"),2)
            self.assertEqual(opener_watch_frames(s,action,"punish"),0)
            s["p2"].update(move=606,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["p2"]["x"]=1.917
            self.assertNotIn("retreat",options(s,"react"))
            s["p2"]["move_frame"]=15
            self.assertIsNone(mai_strike_guard(s))

    def test_viper_nonlethal_drive_cancel_reserves_defensive_meter(self):
        from mai_combat import combo_funded
        s=sample()
        s["p1"].update(move=623,drive=4.03,combo=1)
        s["p2"].update(id=30,move=209,hitstun=22,life=9400)
        candidates=[]
        def pick(state, context, pool):
            candidates.extend(pool)
            return "light_ryu"
        AssistRoute("intercept",s,recipe_picker=pick).choose_recipe(s)
        self.assertIn("light_ryu",candidates)
        self.assertNotIn("drive",candidates)
        self.assertFalse(any(name.startswith("drc_") for name in candidates))
        self.assertTrue(combo_funded(s,3,finishes=True))
        s["p1"]["drive"]=4.5
        self.assertTrue(combo_funded(s,3))

    def test_viper_guard_during_recovery_and_on_both_sides(self):
        from mai_combat import mai_strike_guard, recovery_guard
        for side, back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=623,move_frame=26)
            s["p2"].update(id=30,move=615,move_frame=4,x=side*1.58)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"]["move"]=635
            self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=25
            self.assertIsNone(mai_strike_guard(s))
            s["p2"].update(move=615,move_frame=4,x=side*2.5)
            self.assertIsNone(mai_strike_guard(s))

    def test_viper_retreat_checks_only_uncovered_heavy_rush(self):
        s=sample()
        s["p1"].update(move=5,drive=3.59)
        s["p2"].update(id=30,move=13,move_frame=7,x=1.4842)
        self.assertNotIn("rush",options(s,"after_block"))
        self.assertIn("rush_low",options(s,"after_block"))
        self.assertIsNone(AssistRoute("rush",s).step(s))
        covered=dict(s,fan_in_flight=True)
        self.assertIn("rush",options(covered,"after_block"))
        route=AssistRoute("rush",covered)
        self.assertEqual(route.step(covered),("parry",))
        s["p1"]["move"]=480
        self.assertIsNone(route.step(s))

    def test_damage_samples_across_unlogged_actions_and_rounds(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=489,life=8000)
        s["p2"].update(id=30,move=606,move_frame=5)
        book.observe(s)
        hit=finish(s,0,840)
        hit["frame"]=s["frame"]+52
        hit["p1"].update(move=205)
        hit["p2"].update(move=969,move_frame=12,combo=1)
        book.observe(hit)
        book.observe(copy.deepcopy(hit))
        follow=finish(hit,0,700)
        book.observe(follow)
        # Mid-round reconnects and the next round have separate baselines.
        next_round=finish(follow,0,500)
        next_round["round"]+=1
        book.observe(next_round)
        rows=book.db.execute("""SELECT frame-previous_frame, previous_life-life,
            previous_enemy_move,enemy_move FROM incoming_damage_samples ORDER BY frame""").fetchall()
        self.assertEqual(rows,[(52,840,606,969),(10,700,969,969)])

    def test_sagat_medium_punish_cancels_before_pushback(self):
        from mai_combat import DriveExtension
        s=sample()
        s["p1"].update(move=616,move_frame=5,margin=24,combo=1,drive=5)
        s["p2"].update(id=25,x=.65,hitstun=28)
        for move in (205,213):
            s["p2"]["move"]=move
            route=DriveExtension(s,"punish")
            self.assertEqual(route.step(s),("parry",))
        s["p2"]["move"]=209
        self.assertEqual(DriveExtension(s,"punish").stage,"link_heavy")

    def test_drive_sa2_avoids_last_two_drive_bars_after_medium(self):
        from mai_combat import DriveExtension
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=616,combo=3,drive=1.984,sa=2)
            s["p2"].update(id=25,move=205,x=side*.65,hitstun=24)
            route=DriveExtension(s,"punish")
            route.enter("medium",s)
            route.hits=2
            route.planned_ender="sa2"
            self.assertEqual(route.step(s),(back,"heavy","special"))
            s["frame"]+=3
            self.assertEqual(route.step(s),(back,))

    def test_sagat_waits_on_retreating_pokes_and_corner_heavy(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=9,x=side*7)
            s["p2"].update(id=25,move=13,move_frame=5,x=side*5.55)
            self.assertEqual(opener_watch_frames(s,"standing_medium","react"),3)
            s.update(approaching=True)
            s["p2"].update(move=9,move_frame=13,x=side*5.6)
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),3)
            self.assertEqual(opener_watch_frames(s,"heavy","punish"),0)
            s["p2"].update(move=633,move_frame=2,x=side*5.23)
            s["known_normal"]=True
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_sparring_uses_measured_damage_without_double_cancel_into_burnout(self):
        from mai_combat import recipe_context
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        for mode in (2,3):
            s=sample()
            s.update(mode=mode)
            s["p1"].update(move=5,drive=6,sa=2)
            s["p2"].update(id=25,move=5,life=4500)
            ctx=recipe_context(616,.7,.7,0,6,2,1,"react")
            for recipe,extra in (("double_drc_sa2",2500),("drc_sa2",2100),("light_ryu",600)):
                book.remember_recipe(ctx,recipe,extra)
                book.remember_recipe(ctx,recipe,extra)
            r=AssistRoute("medium",s,recipe_picker=book.pick_recipe)
            r.step(s)
            hit=finish(s,600,0)
            hit["p1"].update(move=616,combo=1)
            hit["p2"].update(move=205,hitstun=24)
            self.assertEqual(r.step(hit),("parry",))
            self.assertEqual(r.recipe,"drc_sa2")
            self.assertFalse(r.extension.double_rush)

    def test_equal_damage_prefers_meterless_cancel_in_sparring(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=dict(sample(),mode=2)
        pool=["od_bee_no_sa","light_ryu"]
        for _ in range(2):
            for recipe in pool:
                book.remember_recipe("same",recipe,512)
        self.assertEqual(book.pick_recipe(s,"same",pool),"light_ryu")
        self.assertEqual(book.pick_recipe(s,"new",pool),"light_ryu")
        self.assertEqual(book.pick_recipe(s,"new",pool,practice=True),"od_bee_no_sa")

    def test_second_cancel_budget_and_sagat_second_rush_input(self):
        from mai_combat import DriveExtension
        for phase in ("react","combo_drill"):
            s=dict(sample(),mode=2)
            s["p1"].update(move=616,move_frame=5,combo=3,drive=2.6,sa=2)
            s["p2"].update(id=25,move=205,hitstun=24)
            route=DriveExtension(s,phase)
            route.double_rush=True
            route.planned_ender="sa2"
            route.enter("medium",s)
            route.hits=2
            if phase=="react":
                self.assertNotIn("parry",route.step(s))
                self.assertFalse(route.extra_cancel)
                route.extra_cancel=True
                route.enter("cancel",s)
                self.assertIsNone(route.step(s))
            else:
                self.assertEqual(route.step(s),("parry",))
                self.assertTrue(route.extra_cancel)
                s["frame"]+=6
                s["p1"].update(move=761,move_frame=6)
                self.assertEqual(route.step(s),("left","heavy"))

    def test_sagat_openers_wait_for_the_following_strike(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            for phase,action,mai_move,target,dist,strike in (
                    ("after_block","intercept",5,9,1.155,627),
                    ("approach_check","intercept",5,9,1.068,627),
                    ("react","standing_medium",9,5,1.371,611),
                    ("react","standing_medium",9,5,1.424,611)):
                s=sample()
                s["p1"].update(move=mai_move,drive=3)
                s["p2"].update(id=25,move=target,move_frame=2 if target==9 else 9,x=side*dist)
                s["approaching"]=target==9
                self.assertEqual(opener_watch_frames(s,action,phase),3)
                self.assertEqual(opener_watch_frames(s,action,"punish"),0)
                s["p2"].update(move=strike,move_frame=0,margin=27)
                s["known_normal"]=True
                self.assertEqual(options(s,"react"),{"guard":1})
                s["p2"]["move_frame"]=3
                self.assertEqual(options(s,"react"),{"timed_parry":1})
            s["p2"].update(move=9,move_frame=11,x=side*1.288)
            s["approaching"]=True
            self.assertEqual(opener_watch_frames(s,"intercept","react"),0)

    def test_sagat_uncovered_rush_from_walk_back_is_rejected_before_dash(self):
        from mai_combat import RUSH_OPENERS
        s=sample()
        s["p1"].update(move=9)
        s["p2"].update(id=25,move=13,move_frame=1,x=1.834)
        self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
        self.assertIsNone(AssistRoute("rush",s).step(s))
        covered=dict(s,fan_in_flight=True)
        r=AssistRoute("rush",covered)
        self.assertEqual(r.step(covered),("parry",))
        s=copy.deepcopy(s)
        s["p1"].update(move=480)
        s["p2"].update(move=5,x=1.50)
        self.assertIsNone(r.step(s))

    def test_medium_pushback_uses_the_cancel_window_on_contact(self):
        for side in (1,-1):
            s=sample()
            s["p1"].update(move=5,drive=1.5,sa=.4)
            s["p2"].update(id=25,move=855,x=side*.7)
            r=AssistRoute("medium",s,"punish",recipe_picker=lambda _,ctx,pool:pool[0])
            self.assertEqual(r.step(s),("assist","medium"))
            hit=finish(s,720,0)
            hit["p1"].update(move=616,combo=1,move_frame=5,stop=10)
            hit["p2"].update(move=205,hitstun=28,x=side*.65)
            self.assertEqual(r.step(hit),("left" if side==1 else "right","special"))
            self.assertEqual(r.recipe,"light_ryu")

    def test_drive_parry_budget_direction_and_distance(self):
        from mai_combat import contact_parry
        s=sample()
        s.update(known_normal=True)
        s["p1"].update(move=5,drive=5)
        s["p2"].update(id=25,move=640,move_frame=5,x=1.25)
        self.assertEqual(options(s,"react"),{"timed_parry_low":1})
        self.assertEqual(inputs("timed_parry_low","left",s),[(("right","down","parry"),3),(("right","down"),3)])
        for changes in ({"burnout":True},{"p1":dict(s["p1"],drive=.5)},
                        {"p2":dict(s["p2"],x=3)},{"p2":dict(s["p2"],move=715)}):
            self.assertIsNone(contact_parry(dict(s,**changes)))
        s["p2"].update(move=855,move_frame=20)
        self.assertEqual(inputs("impact_parry","right",s)[0],(("left","parry"),8))

    def test_match_keeps_proven_conversion_and_uses_picker_outside_super_kill_range(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        for _ in range(5):
            book.remember_recipe("hit","sa1",1100)
        self.assertEqual(book.pick_recipe(s,"hit",["drc_no_sa","sa1"]),"sa1")
        s["p1"].update(move=5,sa=1)
        s["p2"].update(move=5,life=1900)
        pick=Mock(return_value="drc_sa1")
        r=AssistRoute("medium",s,recipe_picker=pick)
        r.step(s)
        hit=finish(s,600,0)
        hit["p1"].update(move=616,combo=1)
        self.assertEqual(r.step(hit),("parry",))
        self.assertIn("drc_sa1",pick.call_args.args[2])

    def test_punish_can_reuse_matching_grounded_rush_drills(self):
        from mai_combat import recipe_context
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"]["move"]=605
        def ctx(gap,phase):
            return recipe_context(605,gap,0,0,5,3,1,phase)
        pool=["drc_no_sa","drc_sa3","light_bee"]
        for _ in range(2):
            book.remember_recipe(ctx(.9,"combo_drill"),"drc_sa3",3000)
            book.remember_recipe(ctx(1.2,"combo_drill"),"drc_no_sa",1400)
        self.assertEqual(book.pick_recipe(s,ctx(.9,"punish"),pool),"drc_sa3")
        self.assertEqual(book.pick_recipe(s,ctx(1.2,"punish"),pool),"drc_no_sa")
        for _ in range(2):
            book.remember_recipe(ctx(.9,"punish"),"drc_sa3",0)
            book.remember_recipe(ctx(.9,"punish"),"light_bee",800)
        self.assertEqual(book.pick_recipe(s,ctx(.9,"punish"),pool),"light_bee")

    def test_manual_light_ryu_on_heavy_punish_uses_distinct_frames(self):
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(move=5,drive=1.9,sa=.25)
            s["p2"].update(move=633,x=side*.7,id=25)
            r=AssistRoute("heavy",s,"punish",recipe_picker=lambda s,c,p:p[0])
            r.step(s)
            hit=finish(s,480,0)
            hit["p1"].update(move=605,combo=1,stop=12)
            hit["p2"].update(move=214,x=side*1.01,hitstun=29)
            for elapsed,keys in ((0,("down",)),(0,("down",)),(1,("down",back)),(2,(back,"light"))):
                hit["frame"]=20+elapsed
                self.assertEqual(r.step(hit),keys)
            self.assertEqual(r.recipe,"manual_light_ryu")

    def test_drive_lead_pressure_on_contact_and_knockdown(self):
        from mai_combat import pressure_walk_window
        s=sample()
        s["p1"].update(move=5,drive=4)
        s["p2"].update(id=25,move=5,x=1.16,move_frame=10,drive=1.3)
        self.assertEqual(options(s,"react"),{"heavy":1})
        r=AssistRoute("heavy",s)
        self.assertEqual(r.step(s),("assist","heavy"))
        block=copy.deepcopy(s)
        block["p1"].update(move=605,stop=10)
        block["p2"].update(move=173,blocks=1,blocked_move=605,blockstun=15)
        self.assertEqual(r.step(block),("left","special"))
        self.assertIsNone(r.confirmed)
        self.assertIsNone(r.step(dict(block,burnout=True)))
        s["p2"].update(move=344,move_frame=8,margin=30,x=1.88,full_invuln=2)
        self.assertTrue(pressure_walk_window(s))
        self.assertEqual(options(s,"react"),{"walk":1})
        s["p2"]["move_frame"]=25
        self.assertFalse(pressure_walk_window(s))

    def test_burnout_can_check_an_approach_and_reclaim_a_negative_turn(self):
        from mai_combat import check_approach,take_turn,NORMALS
        s=sample()
        s.update(burnout=True,approaching=True,known_normal=True)
        s["p1"].update(move=512,x=7.6)
        s["p2"].update(id=25,x=6.4,move=9,move_frame=8)
        self.assertEqual(check_approach(s),"intercept")
        self.assertEqual(AssistRoute("intercept",s,"approach_check").step(s),("down","medium"))
        s["p1"].update(move=125,blockstun=1,blocked_move=633)
        s["p2"].update(move=633,x=6.7,move_frame=21,margin=26)
        s["recent_block"]=True
        self.assertEqual(NORMALS[25,633].on_block,-5)
        self.assertEqual(take_turn(s),"quick_punish")
        self.assertIsNone(take_turn(dict(s,rush_path="rush_cancel/633")))
        self.assertIsNone(take_turn(dict(s,p1=dict(s["p1"],blocked_move=640),p2=dict(s["p2"],move=640))))
        s["p1"]["blockstun"]=6
        self.assertIsNone(take_turn(s))

    def test_opponent_burnout_tracks_block_contact_and_recovery(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=605)
        s["p2"].update(id=25,drive=.3)
        book.observe(s)
        block=copy.deepcopy(s)
        block["frame"]+=1
        block["p2"].update(drive=0,blocks=1,blocked_move=605)
        book.observe(block)
        refill=copy.deepcopy(block)
        refill["frame"]+=1
        refill["p2"]["drive"]=2
        book.observe(refill)
        self.assertTrue(refill["opponent_burnout"])
        self.assertEqual(refill["block_drive_damage"],.3)
        full=copy.deepcopy(refill)
        full["frame"]+=1
        full["p2"]["drive"]=6
        book.observe(full)
        self.assertFalse(full["opponent_burnout"])
        self.assertEqual(book.db.execute("select event from system_events").fetchall(),[("opponent_burnout_on_block",)])

    def test_modern_recipe_rotation_and_match_damage(self):
        s=sample()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"practice.db"
            book=Notebook(path)
            try:
                pool=["drive","light_bee","sa2"]
                for i,(recipe,extra,clipped) in enumerate((("drive",0,0),("light_bee",700,0),("sa2",200,1),
                                                            ("drive",0,0),("light_bee",650,0),("sa2",0,0))):
                    self.assertEqual(book.pick_recipe(dict(s,mode=2),"hit",pool,practice=True),recipe)
                    book.remember_recipe("hit",recipe,extra,clipped)
                    book.db.execute("insert into recipe_attempts values(?,?,?,?,?)",(i,"hit",recipe,extra,clipped))
                book.db.commit()
                self.assertEqual(book.pick_recipe(s,"hit",pool),"light_bee")
                self.assertEqual(book.pick_recipe(s,"hit",["drive","sa2"]),"sa2")
            finally:
                book.db.close()
            book=Notebook(path)
            try:
                self.assertEqual(book.pick_recipe(s,"hit",pool),"light_bee")
                self.assertEqual(book.recipe_counts["hit","sa2"],2)
                self.assertEqual(list(book.recipe_damage["hit","sa2"]),[0])
            finally:
                book.db.close()

    def test_modern_medium_light_bee_requires_both_hits(self):
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5,sa=0,drive=.8)
            s["p2"].update(move=5,x=.7*side)
            choices=[]
            def pick(_,context,candidates):
                choices.extend(candidates)
                return "medium_light_bee"
            route=AssistRoute("medium",s,recipe_picker=pick)
            self.assertEqual(route.step(s),("assist","medium"))
            hit=finish(s,600,0)
            hit["p1"].update(move=616,combo=1,move_frame=6,margin=25)
            hit["p2"].update(move=209,hitstun=24)
            self.assertEqual(route.step(hit),())
            self.assertEqual(choices,["medium_light_bee","light_ryu","light_bee"])
            route.step(hit)
            self.assertEqual(len(choices),3)
            hit["frame"]=32
            hit["p1"]["move_frame"]=22
            self.assertEqual(route.step(hit),("down","light"))
            hit["p2"]["blocks"]+=1
            self.assertIsNone(route.step(hit))
            hit["p2"]["blocks"]-=1
            hit["p1"].update(move=613,combo=2)
            hit["frame"]=35
            self.assertEqual(route.step(hit),("down","left" if side==1 else "right","special"))

    def test_neutral_offense_yields_to_live_threats(self):
        from mai_combat import open_ground
        s=sample()
        s["p1"].update(move=5,x=0)
        s["p2"].update(id=20,move=5,move_frame=10,x=2.8,input_bits=0)
        self.assertEqual(options(s,"react"),{"walk":9})
        s["p2"]["x"]=3.8
        self.assertTrue(set(options(s,"fan_setup"))<={"held_fan","double_fan","od_fan","fan"})
        s["p2"]["x"]=.99
        self.assertIn("medium",options(s,"react"))
        self.assertEqual(AssistRoute("medium",s).step(s),("assist","medium"))
        for change in ({"move":901},{"input_bits":17},{"hitstun":4}):
            self.assertFalse(open_ground(dict(s,p2=dict(s["p2"],**change))))
        self.assertFalse(open_ground(dict(s,pending_input=True)))

    def test_long_poke_links_only_with_reach_and_counter_hit_time(self):
        s=sample()
        s["p1"].update(move=5,sa=0,drive=.8)
        s["p2"].update(id=20,move=6,move_frame=8,x=1.449)
        self.assertEqual(options(s,"react"),{"standing_medium":1})
        r=AssistRoute("standing_medium",s,recipe_picker=lambda *args:"light_bee")
        self.assertEqual(r.step(s),("medium",))
        hit=finish(s,700,0)
        hit["p1"].update(move=610,combo=1,margin=24,move_frame=21)
        hit["p2"].update(x=1.29,hitstun=5)
        self.assertNotIn("medium",r.step(hit))
        hit["p2"]["hitstun"]=14
        self.assertEqual(r.step(hit),("down","medium"))
        hit["frame"]+=5
        hit["p1"].update(move=623,combo=2)
        hit["p2"]["lost"]+=400
        self.assertEqual(r.step(hit),("down","left","special"))

    def test_cashout_options_distinguish_ca_and_no_super(self):
        for sa,hp,label in ((0,1,"no_sa"),(1,1,"sa1"),(2,1,"sa2"),(3,.26,"sa3"),(3,.25,"ca")):
            s=sample()
            s["mode"]=2
            s["p1"].update(move=5,hp=hp,life=int(hp*10000),sa=sa,drive=6)
            s["p2"].update(move=5,x=.7)
            candidates=[]
            recipe="double_drc_"+label
            def pick(_,context,pool):
                candidates.extend(pool)
                return recipe
            r=AssistRoute("medium",s,"combo_drill",recipe_picker=pick)
            r.step(s)
            hit=finish(s,600,0)
            hit["p1"].update(combo=1,move=616)
            hit["p2"].update(hitstun=22)
            self.assertEqual(r.step(hit),("parry",))
            self.assertIn(recipe,candidates)
            self.assertNotIn("double_drc_ca" if label!="ca" else "double_drc_sa3",candidates)
            self.assertEqual(r.extension.planned_ender,label)
            self.assertTrue(r.extension.double_rush)
            hit["p1"].update(sa=3,move=1012,move_frame=20,combo=5)
            r.extension.enter("finish",hit)
            r.extension.finisher_base=4
            keys=r.extension.step(hit)
            self.assertEqual("special" in keys,label in ("sa3","ca"))

    def test_held_od_fan_requires_a_confirm_before_heavy(self):
        s=sample()
        s.update(mode=2,recent_block=True)
        s["p1"].update(move=5,drive=5,sa=2)
        s["p2"].update(move=615,x=.68)
        r=AssistRoute("heavy",s,"punish",recipe_picker=lambda s,ctx,pool:next(k for k in pool if k=="fan_pc_sa2"))
        self.assertEqual(r.step(s),("assist","heavy"))
        hit=finish(s,960,0)
        hit["p1"].update(move=605,combo=1)
        hit["p2"].update(move=209,hitstun=25)
        self.assertEqual(r.step(hit),("assist","special"))
        hit["p1"].update(move=906,move_frame=8)
        self.assertEqual(r.step(hit),("assist","special"))
        hit["p1"].update(move_frame=22)
        self.assertEqual(r.step(hit),())
        hit["p1"].update(combo=3,margin=25)
        self.assertEqual(r.step(hit),("assist","heavy"))
        hit["p1"].update(move=605,combo=4)
        self.assertEqual(r.step(hit),("down",))

    def test_leaderboard_requires_continuous_damage_and_actual_super_hit(self):
        from mai_combat import combo_bests
        book=Notebook(":memory:")
        try:
            s=sample()
            s["p1"].update(sa=0,move=5)
            def event(t,move,hp,hits):
                return [t,move,5,4,0,2000,hp,0,0,hits]
            for eid,ender in enumerate((1235,1239,1219,1200,1012),1):
                ev=[event(1,616,9400,1),event(2,ender,8500,2),event(3,5,8500,0)]
                book.db.execute("insert into exchanges(id,round_id,fighter,action,before_json,events_json) values(?,?,?,?,?,?)",
                                (eid,8,20,"medium",json.dumps(s),json.dumps(ev)))
                book.db.execute("insert into combo_routes values(?,?,?,?)",(eid,"confirmed",2,1500))
            self.assertEqual(set(combo_bests(book.db,20)),{"CA","SA3","SA2","SA1","no_SA","no_bar"})
            # A second exchange after reset or a super flash without additional
            # damage must not lift this record.
            ev=[event(1,616,9400,1),event(2,5,9400,0),event(3,1239,6000,2)]
            book.db.execute("update exchanges set events_json=? where id=2",(json.dumps(ev),))
            ev=[event(1,616,9400,1),event(2,605,8500,2),event(3,1219,8500,2)]
            book.db.execute("update exchanges set events_json=? where id=3",(json.dumps(ev),))
            self.assertNotIn("CA",combo_bests(book.db))
            self.assertNotIn("SA2",combo_bests(book.db))
        finally:
            book.db.close()

    def test_honda_oicho_as_grounded_hitstun_ends(self):
        from mai_combat import throw_response
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=218,move_frame=16,margin=19,hitstun=3)
            s["p2"].update(id=20,x=1.18*side,move=993,move_frame=0)
            self.assertEqual(options(s,"react"),{"jump_grab":1})
            self.assertEqual(inputs("jump_grab","right",s),[(("up",),6)])
            for updates in ({"hitstun":7},{"margin":24},{"move":623},{"y":.3},{"stop":3}):
                changed=copy.deepcopy(s)
                changed["p1"].update(updates)
                self.assertIsNone(throw_response(changed))

    def test_honda_grab_buffers_jump_at_end_of_blockstun(self):
        from mai_combat import opener_watch_frames,throw_response
        s=sample()
        s["p1"].update(move=161,blockstun=5)
        s["p2"].update(id=20,move=993,move_frame=0,x=1.0)
        self.assertEqual(options(s,"rush_cancel/603/993"),{"jump_grab":1})
        self.assertEqual(inputs("jump_grab","right",s),[(("up",),8)])
        s["p1"]["blockstun"]=7
        self.assertIsNone(throw_response(s))
        s["p1"].update(move=174,blockstun=0)
        s["p2"].update(move=5,move_frame=0,x=.945)
        self.assertEqual(opener_watch_frames(s,"intercept","after_block"),3)
        self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)

    def test_sagat_uncovered_rush_and_low_drive_standing_medium(self):
        from mai_combat import RUSH_OPENERS, opener_watch_frames, raw_rush_allowed
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=9,drive=4.55)
            s["p2"].update(id=25,x=2.31*side,move=13,move_frame=0)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            self.assertIsNone(AssistRoute("rush_low",s,"react").step(s))
            route=AssistRoute("rush_throw",dict(s,fan_in_flight=True),"react")
            self.assertEqual(route.step(dict(s,fan_in_flight=True)),("parry",))
            self.assertIsNone(route.step(s))
            s["p2"].update(x=1.397*side,move=5,sa=3)
            s["p1"].update(move=5,drive=1.181)
            self.assertTrue(raw_rush_allowed(s,"rush_low"))
            self.assertEqual(opener_watch_frames(s,"standing_medium","after_block"),4)
            self.assertEqual(opener_watch_frames(s,"heavy","punish"),0)
            self.assertEqual(opener_watch_frames(dict(s,p2=dict(s["p2"],sa=2)),"standing_medium","react"),0)
            s["p2"].update(move=627,move_frame=0,margin=26)
            self.assertNotIn("standing_medium",options(s,"react"))

    def test_sagat_low_and_overhead_use_opposite_guard_stances(self):
        from mai_combat import mai_strike_guard,recovery_guard
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=25,move=640,move_frame=1,x=1.75*side)
            self.assertEqual(options(s,"react"),{"guard":1})
            back="left" if side==1 else "right"
            self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"].update(move=667,move_frame=5)
            self.assertEqual(mai_strike_guard(s),"stand_guard")
            self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=30
            self.assertIsNone(mai_strike_guard(s))

    def test_honda_long_rush_checks_cover_and_opponent_super(self):
        from mai_combat import RUSH_OPENERS
        for sign in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,drive=3.65)
            s["p2"].update(id=20,move=5,x=2.34*sign,sa=2.558)
            choices=options(s,"react")
            self.assertNotIn("rush",choices)
            self.assertNotIn("rush_throw",choices)
            self.assertIsNone(AssistRoute("rush_throw",s).step(s))
            self.assertIsNone(AssistRoute("rush",s).step(s))
            self.assertIn("rush_low",choices)
            route=AssistRoute("rush_low",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["p2"].update(sa=3,x=1.95*sign)
            self.assertIsNone(route.step(s))
            s["p2"]["x"]=2.34*sign
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            s["fan_in_flight"]=True
            self.assertIsNotNone(route.step(s))
            self.assertIn("rush_throw",options(s,"react"))

    def test_honda_oicho_startup_and_confirmed_escape(self):
        from mai_combat import throw_defense_result,throw_response
        for side in (-1,1):
            for move in (983,993,998):
                s=sample()
                s["p1"].update(move=175,blockstun=0)
                s["p2"].update(id=20,move=move,move_frame=0,x=side*1.33)
                self.assertEqual(options(s,"rush_cancel/"+str(move)),{"jump_grab":1})
                s["read_lag_frames"]=3
                self.assertIsNone(throw_response(s))
                s["read_lag_frames"]=0
                s["p1"]["move"]=623
                self.assertIsNone(throw_response(s))
                def event(mai,honda,height,frame):
                    return [0,mai,honda,4,0,9500,8000,0,0,0,0,height,frame]
                air=event(36,move,.5,7)
                self.assertIn("未確認",throw_defense_result("jump_grab",[air],20))
                self.assertEqual(throw_defense_result("jump_grab",[air,event(36,move,.7,9)],20),"確認跳開大銀杏投")
                self.assertEqual(throw_defense_result("jump_grab",[event(move+2,move+1,0,0)],20),"大銀杏投命中")
                takeoff=event(33,move,0,6)
                jumped=event(36,move,0,8)
                recovery=event(36,move,.2,9)
                self.assertEqual(throw_defense_result("jump_grab",[takeoff,jumped,recovery],20),"確認跳開大銀杏投")
                self.assertIn("未確認",throw_defense_result("jump_grab",[takeoff,recovery],20))

    def test_honda_low_drive_parry_before_second_corner_strike(self):
        from mai_combat import contact_parry
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,x=7.65*side,move=175,drive=1.14,blocked_move=619,blockstun=2)
            s["p2"].update(id=20,x=5.75*side,move=902,move_frame=14)
            s["approaching"]=True
            self.assertEqual(options(s,"after_block"),{"timed_parry":1})
            for updates in ({"drive":.39},{"blockstun":5},{"hitstun":4},{"stop":8}):
                with self.subTest(updates=updates):
                    changed=copy.deepcopy(s)
                    changed["p1"].update(updates)
                    self.assertIsNone(contact_parry(changed))
            s["burnout"]=True
            self.assertIsNone(contact_parry(s))

    def test_honda_headbutt_parry_at_low_drive_midscreen(self):
        from mai_combat import contact_parry
        for move,frame,distance in ((900,11,1.67),(901,12,1.80),(902,14,1.837)):
            for side in (-1,1):
                s=sample()
                s.update(approaching=True,cornered=False)
                s["p1"].update(move=175,drive=.709,blocked_move=619,blockstun=2)
                s["p2"].update(id=20,move=move,move_frame=frame,x=distance*side)
                self.assertEqual(options(s,"after_block"),{"timed_parry":1})
                toward="left" if side<0 else "right"
                back="right" if side<0 else "left"
                self.assertEqual(inputs("timed_parry",toward,s)[0][0],(back,"parry"))
                for change in ({"drive":.50},{"stop":3},{"blockstun":3}):
                    self.assertIsNone(contact_parry(dict(s,p1=dict(s["p1"],**change))))
                for change in ({"x":2.5*side},{"move_frame":19},{"id":16}):
                    self.assertIsNone(contact_parry(dict(s,p2=dict(s["p2"],**change))))
                self.assertIsNone(contact_parry(dict(s,approaching=False)))
                self.assertIsNone(contact_parry(dict(s,read_lag_frames=2)))

    def test_honda_perfect_parry_carries_to_the_headbutt_landing(self):
        for headbutt,landing in ((900,907),(901,908),(902,908)):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=20,move=headbutt,x=1.25)
            book.observe(s)
            s=finish(s,0,0)
            s["p1"].update(move=486,stop=1,perfect_contact=True)
            book.observe(s)
            for _ in range(7):
                s=finish(s,0,0)
                book.observe(s)
                self.assertEqual(s["parried_move"],headbutt)
            s=finish(s,0,0)
            s["p1"].update(move=5,stop=0,perfect_contact=False)
            s["p2"].update(move=landing,move_frame=4,margin=19,x=1.01)
            book.observe(s)
            phase=book.context(s)[0]
            self.assertEqual(phase,"parry_punish")
            self.assertEqual(options(s,phase),{"heavy":1})
            self.assertEqual(AssistRoute("heavy",s,phase).step(s),("assist","heavy"))
            s=finish(s,0,0)
            s["p2"].update(move=5)
            book.observe(s)
            self.assertIsNone(s["parried_move"])

    def test_honda_uncovered_rush_low_into_retreat(self):
        from mai_combat import raw_rush_allowed
        for move,distance in ((13,1.879),(14,2.006)):
            for side in (-1,1):
                s=sample()
                s["p1"].update(id=28,move=9,drive=5)
                s["p2"].update(id=20,move=move,x=side*distance,sa=2.4)
                self.assertFalse(raw_rush_allowed(s,"rush_low"))
                self.assertNotIn("rush_low",options(s,"react"))
                self.assertIsNone(AssistRoute("rush_low",s,"react").step(s))
                self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))
                self.assertTrue(raw_rush_allowed(dict(s,p2=dict(s["p2"],move=5)),"rush_low"))

    def test_honda_landing_punish_after_oicho_whiffs(self):
        for side in (-1,1):
            for move in (983,993,998):
                s=sample()
                s["p1"].update(move=39,move_frame=0,margin=3)
                s["p2"].update(id=20,x=side*1.107,move=move,move_frame=46,margin=61)
                self.assertFalse(ground_threat(s,"react"))
                self.assertEqual(punish_action(s,False),"heavy")
                self.assertEqual(options(s,"punish"),{"heavy":1})
                self.assertIsNotNone(AssistRoute("heavy",s,"punish").step(s))
                for change in ({"move_frame":8},{"move_frame":59},{"move":move+1},{"x":side*1.6}):
                    self.assertIsNone(punish_action(dict(s,p2=dict(s["p2"],**change)),False))
                self.assertIsNone(punish_action(dict(s,p1=dict(s["p1"],y=.4)),False))

    def test_honda_waits_before_buffering_low_into_oicho(self):
        from mai_combat import opener_watch_frames
        for mai,honda,frame in ((39,9,0),(9,5,1),(4,5,0)):
            s=sample()
            s.update(approaching=True)
            s["p1"].update(move=mai)
            s["p2"].update(id=20,move=honda,x=1.22,move_frame=frame)
            self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p2"].update(move=983,move_frame=0)
            self.assertEqual(options(s,"react"),{"jump_grab":1})

    def test_honda_corner_waits_for_stationary_oicho_or_walk_into_2mp(self):
        from mai_combat import opener_watch_frames, recovery_guard
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,x=side*7.65,move=5,move_frame=0)
            s["p2"].update(id=20,x=side*6.85,move=5,move_frame=3)
            self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
            self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
            s["p2"].update(move=993,move_frame=1)
            self.assertEqual(options(s,"throw_defense"),{"jump_grab":1})
            s.update(approaching=True)
            s["p1"].update(move=9,move_frame=3,x=side*7.4875)
            s["p2"].update(move=9,move_frame=10,x=side*6.1406)
            self.assertEqual(opener_watch_frames(s,"intercept","approach_check"),3)
            self.assertEqual(opener_watch_frames(dict(s,fan_in_flight=True),"intercept","approach_check"),0)
            self.assertEqual(opener_watch_frames(dict(s,p1=dict(s["p1"],move_frame=0)),"intercept","approach_check"),0)
            s["p2"].update(move=619,move_frame=0,margin=27)
            self.assertEqual(recovery_guard(s),("right" if side==1 else "left","down"))
            self.assertNotIn("intercept",options(s,"react"))

    def test_honda_parry_stationary_startup_and_drive_budget(self):
        from mai_combat import combo_funded,contact_parry,raw_rush_allowed
        for move,frame,distance in ((900,6,1.339),(902,10,1.304)):
            s=sample()
            s["p1"].update(move=5,drive=2.95)
            s["p2"].update(id=20,move=move,move_frame=frame,x=distance)
            self.assertEqual(contact_parry(s),"timed_parry")
            for change in ({"stop":1},{"drive":.5},{"blockstun":3}):
                self.assertIsNone(contact_parry(dict(s,p1=dict(s["p1"],**change))))
            self.assertIsNone(contact_parry(dict(s,p2=dict(s["p2"],x=2))))
        s["p1"].update(drive=3.19)
        self.assertFalse(combo_funded(s,2))
        self.assertTrue(combo_funded(dict(s,mode=2),2))
        self.assertTrue(combo_funded(s,2,finishes=True))
        s["p2"].update(move=5,x=1.97,sa=3)
        self.assertFalse(raw_rush_allowed(s,"rush_low"))
        self.assertTrue(raw_rush_allowed(dict(s,fan_in_flight=True),"rush_low"))
        s["p2"].update(sa=2)
        s["p1"].update(drive=2.69)
        self.assertFalse(raw_rush_allowed(s,"rush_low"))
        s["p1"].update(move=480)
        self.assertTrue(raw_rush_allowed(s,"rush_low"))

    def test_honda_headbutt_landing_turn_checks_range_and_advantage(self):
        from mai_combat import take_turn
        s=sample()
        s["p1"].update(move=176,move_frame=21,margin=24,blockstun=2,blocked_move=901)
        s["p2"].update(id=20,move=908,move_frame=17,margin=22)
        for side in (-1,1):
            for distance,action in ((.91,"quick_punish"),(1.29,"intercept"),(1.557,None)):
                s["p2"]["x"]=distance*side
                self.assertEqual(take_turn(s),action)
                if action:
                    self.assertEqual(options(s,"take_turn"),{action:1})
                    self.assertIsNotNone(AssistRoute(action,s,"take_turn").step(s))
                    self.assertIsNone(take_turn(dict(s,burnout=True)))
                    self.assertIsNone(take_turn(dict(s,p1=dict(s["p1"],blocked_move=615))))
            s["p2"]["x"]=1.29*side
            self.assertIsNone(take_turn(dict(s,read_lag_frames=1)))
        s["p2"].update(move=901,move_frame=13,margin=30,x=.81)
        self.assertIsNone(punish_action(s,True))

    def test_honda_waits_for_early_counter_before_committing(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(x=side*7.64,move=5)
            s["p2"].update(id=20,x=side*6.23,move=9,move_frame=3)
            s["approaching"]=True
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),3)
            self.assertEqual(opener_watch_frames(s,"heavy","punish"),0)
            s["p1"]["move_frame"]=1
            s["p2"]["move_frame"]=5
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),5)
            s["p2"]["move_frame"]=7
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),0)
            s["p2"]["x"]=side*6.31
            self.assertEqual(opener_watch_frames(s,"intercept","after_block"),3)
            s["p2"].update(move=983,move_frame=0)
            self.assertEqual(options(s,"throw_defense"),{"jump_grab":1})

    def test_chun_li_corner_heavy_waits_for_a_counterpoke(self):
        from mai_combat import opener_watch_frames
        for side in (1,-1):
            s=sample()
            s["p1"].update(id=28,x=-7*side,move=9,drive=3.67)
            s["p2"].update(id=4,x=-5.59*side,move=5,move_frame=24)
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),2)
            self.assertEqual(opener_watch_frames(s,"heavy","punish"),0)
            s["p2"].update(move=613,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            s["p1"]["drive"]=5.95
            s["p2"].update(move=9,move_frame=15)
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),2)
            s["p2"].update(move=5,move_frame=7)
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),0)
            self.assertIn("heavy",options(s,"approach_check"))

    def test_chun_li_corner_rush_reserves_drive_after_parry(self):
        from mai_combat import raw_rush_allowed
        s=sample()
        s["p1"].update(id=28,x=-7,move=4,drive=2.64)
        s["p2"].update(id=4,x=-5.32,move=13,move_frame=1)
        self.assertFalse(raw_rush_allowed(s))
        self.assertNotIn("rush_low",options(s,"react"))
        self.assertIsNone(AssistRoute("rush_low",s).step(s))
        s["fan_in_flight"]=True
        self.assertTrue(raw_rush_allowed(s))
        s["fan_in_flight"]=False
        s["p1"]["drive"]=3
        route=AssistRoute("rush_low",s)
        self.assertEqual(route.step(s),("parry",))
        s["p1"].update(move=480,drive=2.5)
        self.assertEqual(route.step(s),("right","parry"))

    def test_chun_li_long_uncovered_rush_requires_funded_low(self):
        from mai_combat import RUSH_OPENERS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,drive=5.455)
            s["p2"].update(id=4,x=2.247*side,move=5,input_bits=2)
            def rushes():
                return set(RUSH_OPENERS).intersection(options(s,"react"))
            self.assertEqual(rushes(),{"rush_low"})
            self.assertIsNone(AssistRoute("rush_throw",s).step(s))
            s["p1"]["drive"]=3.612
            self.assertFalse(rushes())
            s["p1"]["drive"]=6
            s["p2"]["move"]=13
            self.assertFalse(rushes())
            s["fan_in_flight"]=True
            self.assertIn("rush_throw",rushes())

    def test_chun_li_long_rush_rechecks_before_dash(self):
        start=sample()
        start["p1"].update(id=28,move=5,drive=5.455)
        start["p2"].update(id=4,x=2.247,move=5)
        route=AssistRoute("rush_low",start)
        self.assertEqual(route.step(start),("parry",))
        s=copy.deepcopy(start)
        s["frame"]+=3
        s["p1"].update(move=489,drive=4.955)
        s["p2"]["x"]=1.99
        self.assertEqual(route.step(s),("right","parry"))
        s["pending_input"]=True
        self.assertIsNone(route.step(s))
        s["pending_input"]=False
        s["p2"]["move"]=13
        self.assertIsNone(route.step(s))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_wakeup_jump_kick_guard_stays_held_through_overlap(self):
        import mai_trainer as trainer
        for sign,back in ((-1,"left"),(1,"right")):
            s=sample()
            s["p1"].update(id=28,x=7.65*sign,move=340,move_frame=20,margin=30)
            s["p2"].update(id=4,x=7.05*sign,move=622,move_frame=1,y=1.45)
            samples=[s]
            for frame,height,separation in ((4,1,0),(5,.8,0),(8,.082,.6)):
                t=copy.deepcopy(s)
                t["frame"]+=frame
                t["p1"]["move_frame"]=21+frame
                t["p2"].update(move_frame=frame,y=height,x=(7.65-separation)*sign)
                samples.append(t)
            feed,keys,hotkeys=Mock(),Mock(),Mock()
            feed.snapshot.side_effect=[*samples,samples[-1]]
            keys.held=set()
            hotkeys.poll.side_effect=[True]+[False]*25
            with (tempfile.TemporaryDirectory() as folder,
                  patch.object(trainer,"ROOT",Path(folder)),
                  patch.object(trainer,"game_window",return_value=77),
                  patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
                  patch.object(trainer,"Keyboard",return_value=keys),patch("builtins.print")):
                with self.assertRaises(StopIteration):
                    trainer.train_combat({"keys":{}},hotkeys,feed)
            # Four consecutive input updates, including two at identical X.
            self.assertEqual([c.args for c in keys.set.call_args_list[:4]],[((back,),)]*4)

    def test_chun_li_midfield_poke_and_throw_spacing(self):
        from mai_combat import opener_watch_frames
        for sign in (1,-1):
            s=sample()
            s["p1"].update(id=28,move=5,move_frame=0)
            s["p2"].update(id=4,move=9,x=sign*1.23)
            s["approaching"]=True
            self.assertEqual(opener_watch_frames(s,"intercept","react"),3)
            s["p2"]["x"]=sign*1.08
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p2"].update(x=sign*.90,move=715,move_frame=1)
            self.assertEqual(options(s,"throw_defense"),{"break_throw":1})
            s["p1"].update(move=9,move_frame=5)
            s["p2"].update(x=sign*1.265,move=5,move_frame=8)
            s["approaching"]=False
            self.assertEqual(opener_watch_frames(s,"intercept","react"),0)
            self.assertIn("intercept",options(s,"react"))

    def test_chun_li_throw_startup_and_contact(self):
        from mai_combat import throw_defense_result
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(id=28,move=181,blockstun=2)
            b.update(id=4,move=715,move_frame=0,x=.962*side)
            self.assertEqual(options(s,"react"),{"break_throw":1})
            b["x"]=1.01*side
            self.assertFalse(throw_window(s))
            b.update(x=.9*side,id=1)
            self.assertFalse(throw_window(s))
            b.update(id=4,move=717)
            a["throw_invuln"]=6
            self.assertFalse(throw_window(s))
            a.update(move=726,throw_invuln=0)
            b.update(move=725,move_frame=1)
            self.assertTrue(throw_window(s))
            b["move_frame"]=9
            self.assertFalse(throw_window(s))
        hits=[[0,726,725,0,0,10000],[2,331,725,0,0,8800]]
        self.assertEqual(throw_defense_result("break_throw",hits,4),"普通投命中")

    def test_chun_li_corner_check_waits_for_the_strike(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            for neutral,attack in ((9,613),(13,608),(5,625)):
                s=sample()
                s["p1"].update(id=28,move=5,x=7*side)
                s["p2"].update(id=4,move=neutral,x=5.8*side,move_frame=0)
                s["approaching"]=neutral==9
                self.assertEqual(opener_watch_frames(s,"intercept","approach_check"),3)
                self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
                s["p2"].update(move=attack,move_frame=0)
                self.assertEqual(options(s,"react"),{"guard":1})

    def test_juri_close_poke_and_landing_parry(self):
        for side,toward in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,move=9,input_bits=toward)
            s["p2"].update(id=16,move=5,x=.87*side,input_bits=toward|2,move_frame=20)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p2"].update(move=660,x=1.41*side,y=0,move_frame=18)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            s["p2"].update(move=715,x=.97*side,move_frame=0)
            self.assertEqual(options(s,"throw_defense"),{"break_throw":1})

    def test_walk_input_spacing_after_throw_tech(self):
        for side,toward in ((1,"right"),(-1,"left")):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=320)
            s["p2"].update(id=16,move=321,x=2.82*side)
            book.observe(s)
            for age in (1,3,11,12):
                frame=copy.deepcopy(s)
                frame["frame"]+=age
                frame["p1"]["move"]=1
                frame["p2"]["move"]=5
                book.observe(frame)
                self.assertEqual("walk" in options(frame,"react"),age>=12)
            book.last_walk_press=(toward,frame["frame"])
            for age in (2,12):
                next_frame=copy.deepcopy(frame)
                next_frame["frame"]+=age
                book.observe(next_frame)
                self.assertEqual("walk" in options(next_frame,"react"),age>=12)

    def test_juri_walk_up_throw_and_wakeup_on_either_side(self):
        for side,toward,back in ((1,8,4),(-1,4,8)):
            s=sample()
            s["p1"].update(id=28,move=9,input_bits=toward)
            s["p2"].update(id=16,x=1.16*side,move=9,move_frame=6,input_bits=back)
            s["approaching"]=True
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p1"].update(move=5,input_bits=back|2,throw_invuln=1)
            s["p2"].update(x=.98*side,move_frame=2)
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            for move in (715,717):
                s["p2"].update(move=move,move_frame=0)
                self.assertEqual(options(s,"throw_defense"),{"break_throw":1})
            s["p1"]["throw_invuln"]=5
            self.assertFalse(throw_window(s))
            s["p1"].update(move=623,throw_invuln=0)
            self.assertFalse(throw_window(s))
            s["p1"]["move"]=5
            s["p2"]["x"]=1.2*side
            self.assertFalse(throw_window(s))

    def test_juri_standing_medium_kick_guard_through_second_hit(self):
        from mai_combat import mai_strike_guard
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=4)
            s["p2"].update(id=16,x=1.76*side,move=612)
            for frame in (0,1,6,9):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
            s["p2"]["move_frame"]=10
            self.assertIsNone(mai_strike_guard(s))

    def test_juri_strike_guard_while_advancing_and_after_side_switch(self):
        from mai_combat import recovery_guard,mai_strike_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=9)
            for move,frame,distance,action in ((634,0,1.866,"guard"),(629,3,1.10,"guard"),
                                               (607,0,1.84,"guard"),(670,16,0.70,"stand_guard")):
                s["p2"].update(id=16,x=distance*side,move=move,move_frame=frame)
                s["rush_path"]="rush_raw/670" if move==670 else None
                self.assertEqual(options(s,s["rush_path"] or "react"),{action:1})
                self.assertEqual(recovery_guard(s),(back,) if action=="stand_guard" else (back,"down"))
            s["p2"]["move_frame"]=22
            self.assertIsNone(mai_strike_guard(s))

    def test_juri_neutral_pokes_at_wall_and_approaching_opponent(self):
        from mai_combat import check_approach,poke_window
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,x=7.65*side,drive=.9)
            s["p2"].update(id=16,move=5,move_frame=9,x=6.43*side)
            self.assertIsNone(check_approach(s))
            self.assertFalse(poke_window(s,"react"))
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["approaching"]=True
            self.assertEqual(check_approach(s),"intercept")
            s["p2"].update(move=9,move_frame=2,x=6.24*side)
            self.assertIsNone(check_approach(s))
            self.assertNotIn("heavy",options(s,"react"))

    def test_juri_stepping_back_after_block_and_at_the_wall(self):
        for side,away in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,x=-6.04*side,move=174,blocked_move=618)
            s["p2"].update(id=16,x=(-6.04+.944)*side,move=13,input_bits=away,move_frame=3)
            self.assertEqual(options(s,"after_block"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s,"after_block").step(s))
            s["p1"].update(x=-7*side,move=5)
            s["p2"].update(x=(-7+1.39)*side,move_frame=5)
            self.assertEqual(options(s,"approach_check"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("heavy",s,"approach_check").step(s))
            s["p2"]["x"]=(-7+1.6)*side
            self.assertEqual(options(s,"react"),{"corner_advance":1})
            s["p2"].update(x=(-7+1.39)*side,move=5,input_bits=away|2)
            self.assertIn("heavy",options(s,"approach_check"))

    def test_juri_tip_range_walk_on_either_side(self):
        for side, enemy_forward in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,move=9,x=7*side)
            s["p2"].update(id=16,move=9,x=5.67*side,input_bits=enemy_forward,move_frame=8)
            s["approaching"]=True
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p2"].update(x=5.61*side,move_frame=16)
            self.assertIn("heavy",options(s,"approach_check"))
            s["p1"]["x"]=0
            s["p2"].update(x=-1.13*side,move_frame=14)
            self.assertIn("intercept",options(s,"react"))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_juri_poke_checks_new_game_frames_before_keydown(self):
        import mai_trainer as trainer
        from mai_combat import opener_watch_frames
        for side, target, attack, delay in ((1,9,634,1),(-1,9,612,1),(1,4,612,2),(1,9,None,2)):
            with self.subTest(side=side,target=target,attack=attack):
                s=sample()
                s["approaching"]=target==9
                x=-6*side if target==9 else 0
                s["p1"].update(id=28,x=x,move=5 if target==9 else 9)
                s["p2"].update(id=16,x=x+1.22*side,move=target,move_frame=4)
                self.assertEqual(opener_watch_frames(s,"intercept","react"),2)
                self.assertEqual(opener_watch_frames(s,"intercept","punish"),0)
                later=[]
                for elapsed in range(1,delay+1):
                    tick=copy.deepcopy(s)
                    tick["frame"]+=elapsed
                    tick["p2"]["move_frame"]+=elapsed
                    if attack and elapsed==delay:
                        tick["p2"].update(move=attack,move_frame=0)
                    later.append(tick)
                # Reading frame zero twice must not use up the observation window.
                samples=iter([s,copy.deepcopy(s),*later,later[-1],later[-1]])
                feed,keys,hotkeys,book=Mock(),Mock(),Mock(),Mock()
                book.round_id=1
                book.context.side_effect=lambda t: ("react",t["p2"]["move"])
                def choose(t,phase,move,prior):
                    choices=options(t,phase)
                    return "intercept" if "intercept" in choices else next(iter(choices))
                book.choose.side_effect=choose
                feed.snapshot.side_effect=samples
                keys.held=set()
                hotkeys.poll.side_effect=[True]+[False]*30
                with (patch.object(trainer.combat,"Notebook",return_value=book),
                      patch.object(trainer,"game_window",return_value=77),
                      patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
                      patch.object(trainer,"Keyboard",return_value=keys),patch("builtins.print")):
                    with self.assertRaises(StopIteration):
                        trainer.train_combat({"keys":{}},hotkeys,feed)
                sent=[call.args[0] for call in keys.set.call_args_list if call.args]
                back="left" if side==1 else "right"
                self.assertEqual(sent[:delay+1],[(back,"down")]*(delay+1))
                self.assertEqual(any("medium" in keys for keys in sent),attack is None)

    def test_optional_parry_outside_light_kick_reach(self):
        s=sample()
        s["p1"].update(id=28,move=9,x=5.47,drive=2.06)
        s["p2"].update(id=16,move=609,x=3.61,move_frame=1)
        self.assertNotIn("parry",options(s,"react"))

    def test_rush_followup_guard_before_entering_standing_reach(self):
        from mai_combat import mai_strike_guard,recovery_guard,rush_options
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=5)
            for move,distance,stance,keys in ((629,1.432,"guard",(back,"down")),
                                               (670,2.22,"stand_guard",(back,))):
                s["p2"].update(id=16,move=move,x=distance*side,move_frame=0)
                for rush in ("rush_raw","rush_cancel"):
                    s.update(rush_path=f"{rush}/{move}",rush_closing=0,rush_to_contact=0)
                    self.assertEqual(rush_options(s),{stance:1})
                    self.assertEqual(options(s,s["rush_path"]),{stance:1})
                    self.assertEqual(recovery_guard(s),keys)
                s["rush_path"]="rush_raw/623"
                self.assertIsNone(mai_strike_guard(s))
                s["rush_path"]=f"rush_raw/{move}"
                s["p2"]["move_frame"]=30
                self.assertIsNone(mai_strike_guard(s))

    def test_juri_forward_medium_punch_blocks_backdash_only_in_range(self):
        from mai_combat import recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=9)
            s["p2"].update(id=16,x=1.759*side,move=668,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"]["x"]=2*side
            self.assertIn("retreat",options(s,"react"))

    def test_juri_late_raw_rush_outside_poke_range(self):
        from mai_combat import rush_check
        s=sample()
        s.update(rush_path="rush_raw",rush_closing=.10)
        s["p1"].update(id=28,move=4)
        s["p2"].update(id=16,move=500,move_frame=14,x=1.76)
        self.assertIsNone(rush_check(s))
        s["p2"]["x"]=1.29
        self.assertEqual(rush_check(s),"intercept")
        s.update(rush_path="rush_raw/629",rush_to_contact=14)
        s["p2"].update(move=629,move_frame=2,x=.90)
        self.assertIsNone(rush_check(s))

    def test_juri_neutral_poke_with_life_lead_or_retreat_at_tip(self):
        from mai_combat import risky_juri_poke
        for side,away in ((1,8),(-1,4)):
            s=sample()
            s["p1"].update(id=28,move=9,life=4600)
            s["p2"].update(id=16,x=1.06*side,move=9,move_frame=5,life=920)
            s["approaching"]=True
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            self.assertIsNone(AssistRoute("intercept",s).step(s))
            s["p2"].update(move=670,move_frame=0)
            s["known_normal"]=True
            self.assertIn("medium",options(s,"startup_check"))
            s["p2"].update(x=1.32*side,move=13,move_frame=6,input_bits=away,life=10000)
            s["approaching"]=False
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["fan_in_flight"]=True
            self.assertFalse(risky_juri_poke(s))

    def test_juri_raw_rush_requires_cover_even_against_low_life(self):
        from mai_combat import RUSH_OPENERS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=9)
            s["p2"].update(id=16,x=2.3*side,move=5,move_frame=0)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            s["p2"].update(x=1.55*side,move=13,move_frame=11)
            s["p2"].update(life=217,hp=.0217)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"fan_pressure")))
            s["fan_in_flight"]=True
            self.assertIn("rush_throw",options(s,"react"))
            self.assertIn("rush_low",options(s,"react"))
            s["fan_in_flight"]=False
            s["p2"].update(move=340,move_frame=1,margin=40)
            self.assertIn("rush",options(s,"react"))

    def test_juri_rush_stops_before_dash_if_cover_expires(self):
        s=sample()
        s["p1"].update(id=28,move=5)
        s["p2"].update(id=16,move=5,x=1.62)
        s["fan_in_flight"]=True
        route=AssistRoute("rush_low",s)
        self.assertEqual(route.step(s),("parry",))
        windup=copy.deepcopy(s)
        windup["frame"]+=3
        windup["p1"]["move"]=480
        windup["fan_in_flight"]=False
        self.assertIsNone(route.step(windup))

    def test_juri_intercept_still_cancels_on_hit_without_fan(self):
        s=sample()
        s["p1"].update(id=28,move=5,drive=5,sa=0)
        s["p2"].update(id=16,move=5,x=1.24)
        route=AssistRoute("intercept",s,prefer_drive=True)
        self.assertEqual(route.step(s),("down","medium"))
        hit=finish(s,500,0)
        hit["p1"].update(move=623,combo=1)
        hit["p2"].update(move=209,hitstun=10)
        self.assertEqual(route.step(hit),("parry",))
        self.assertEqual(route.branch,"drive")

    def test_juri_blocked_light_kick_recovery(self):
        s=sample()
        s["p1"].update(id=28,move=174,blocked_move=609,blockstun=2)
        s["p2"].update(id=16,move=609,x=1.36,move_frame=11,margin=16)
        s["recent_block"]=True
        self.assertNotIn("parry",options(s,"after_block"))

    def test_ingrid_guard_after_cast_and_release_on_contact_or_timeout(self):
        for cast,side,contact in ((900,1,"hit"),(901,-1,"block"),(902,1,"timeout"),(904,-1,"timeout")):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=32,move=cast,move_frame=40,x=3.4*side)
            book.observe(s)
            s=copy.deepcopy(s)
            s["frame"]+=28
            s["p2"].update(move=5,move_frame=20)
            book.observe(s)
            self.assertEqual(options(s,"fan_setup"),{"bait_guard":1})
            self.assertIsNone(FanCast("fan").step(s))
            self.assertIsNone(AssistRoute("rush_low",s).step(s))
            s=copy.deepcopy(s)
            s["frame"]+=10 if contact=="timeout" else 1
            s["p1"]["blocks"]+=int(contact=="block")
            if contact=="hit":
                s["p1"].update(lost=700,life=9300)
            book.observe(s)
            self.assertFalse(s["ingrid_projectile_guard"])
            self.assertIsNotNone(FanCast("fan").step(s))

    def test_ingrid_previous_hit_during_next_cast_keeps_guard(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(id=28,move=9)
        s["p2"].update(id=32,move=902,move_frame=45,x=4.5)
        book.observe(s)
        for elapsed,move,mf,lost in ((15,5,12,0),(38,902,21,700),(44,5,17,700)):
            s=copy.deepcopy(s)
            s["frame"]+=elapsed
            s["p1"].update(lost=lost,life=10000-lost)
            s["p2"].update(move=move,move_frame=mf)
            book.observe(s)
            self.assertTrue(s["ingrid_projectile_guard"])

    def test_ingrid_midrange_rush_needs_cover_against_mobile_opponent(self):
        from mai_combat import RUSH_OPENERS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,drive=6)
            s["p2"].update(id=32,move=13,x=side*1.45)
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            for opener in RUSH_OPENERS:
                self.assertIsNone(AssistRoute(opener,s).step(s))
            s["fan_in_flight"]=True
            route=AssistRoute("rush_throw",copy.deepcopy(s))
            self.assertEqual(route.step(s),("parry",))
            s["fan_in_flight"]=False
            s["p1"].update(move=489,drive=5.5)
            s["p2"]["x"]=side*1.32
            self.assertIsNone(route.step(s))
            s["p2"].update(move=340,move_frame=1,margin=30)
            self.assertIsNotNone(route.step(s))

    def test_ingrid_air_special_keeps_guard_as_blockstun_ends(self):
        from mai_combat import anti_air_window,forward,jump_threat,recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=177,blocked_move=36)
            s["p2"].update(id=32,move=1073,margin=60,length=60)
            for frame,distance,height,stun in ((6,3.62,1.99,11),(16,3.80,1.56,1),(17,3.80,1.5,0)):
                s["p1"]["blockstun"]=stun
                s["p2"].update(move_frame=frame,x=side*distance,y=height)
                self.assertEqual(options(s,"after_block"),{"stand_guard":1})
                self.assertEqual(inputs("stand_guard",forward(s))[0][0],(back,))
                self.assertFalse(anti_air_window(s))
            s["p2"]["y"]=0
            self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["hitstun"]=8
            self.assertFalse(jump_threat(s))
            s["p2"].update(hitstun=0,move=5)
            self.assertFalse(jump_threat(s))
            s["p1"]["move"]=5
            s["p2"].update(move=36,x=side*1.2,y=1.1)
            self.assertTrue(anti_air_window(s))

    def test_ingrid_wakeup_overhead_changes_guard_before_mai_can_act(self):
        from mai_combat import forward,mai_strike_guard,recovery_guard
        for side,back in ((1,"right"),(-1,"left")):
            s=sample()
            s["p1"].update(id=28,x=7.65*side,move=340,move_frame=8,margin=30)
            s["p2"].update(id=32,x=6.95*side,move=661,move_frame=0)
            self.assertTrue(locked(s))
            self.assertEqual(recovery_guard(s),(back,))
            s["p1"]["move_frame"]=27
            s["p2"]["move_frame"]=19
            self.assertFalse(locked(s))
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            self.assertEqual(inputs("stand_guard",forward(s))[0][0],(back,))
            s["p2"]["move_frame"]=23
            self.assertEqual(recovery_guard(s),(back,))
            s["p2"]["move_frame"]=24
            self.assertIsNone(mai_strike_guard(s))
            for move in (640,643):
                s["p2"].update(move=move,move_frame=1)
                self.assertEqual(mai_strike_guard(s),"guard")
                self.assertEqual(recovery_guard(s),(back,"down"))

    def test_ingrid_4mk_guard_expires_after_active_frames(self):
        from mai_combat import mai_strike_guard,recovery_guard
        for side,back in ((1,"left"),(-1,"right")):
            s=sample()
            s["p1"].update(id=28,move=9,drive=6)
            s["p2"].update(id=32,move=670,x=1.86*side,move_frame=1)
            self.assertEqual(options(s,"react"),{"guard":1})
            self.assertEqual(recovery_guard(s),(back,"down"))
            s["p2"]["move_frame"]=11
            self.assertIsNone(mai_strike_guard(s))

    def test_ingrid_long_rush_preserves_funded_low(self):
        from mai_combat import RUSH_OPENERS
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5,drive=5.237)
            s["p2"].update(id=32,move=13,x=2.08*side)
            self.assertEqual(set(RUSH_OPENERS).intersection(options(s,"react")),{"rush_low"})
            self.assertEqual(AssistRoute("rush_low",s).step(s),("parry",))
            s["p1"]["drive"]=4.121
            s["p2"]["move"]=5
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
            s["p1"]["drive"]=6
            s["p2"].update(move=340,move_frame=6,margin=30)
            self.assertIsNone(AssistRoute("rush_low",s).step(s))
            s["fan_in_flight"]=True
            self.assertEqual(AssistRoute("rush_low",s).step(s),("parry",))

    def test_juri_saihasho_after_recovery(self):
        for blocked in (False,True):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=16,x=2.3,move=926,move_frame=14)
            book.observe(s)
            self.assertFalse(s["saihasho_active"])
            s=copy.deepcopy(s)
            s["frame"]+=1
            s["p2"]["move_frame"]=15
            book.observe(s)
            s=copy.deepcopy(s)
            s["frame"]+=35
            s["p2"].update(move=5,move_frame=10)
            book.observe(s)
            self.assertTrue(s["saihasho_active"])
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s=copy.deepcopy(s)
            s["frame"]+=1 if blocked else 45
            s["p1"]["blocks"]+=int(blocked)
            book.observe(s)
            self.assertFalse(s["saihasho_active"])

    def test_juri_od_projectile_keeps_guard_through_first_contact(self):
        for side in (-1,1):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(id=28,move=4)
            s["p2"].update(id=16,move=922,move_frame=10,x=2.38*side)
            book.observe(s)
            self.assertTrue(s["saihasho_od"])
            s=copy.deepcopy(s)
            s["frame"]+=40
            s["p2"].update(move=5,x=1.2*side)
            s["p1"]["blocks"]+=1
            book.observe(s)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            book.observe(s)
            self.assertTrue(s["saihasho_active"])
            s=copy.deepcopy(s)
            s["frame"]+=5
            s["p1"]["blocks"]+=1
            book.observe(s)
            self.assertFalse(s["saihasho_active"])

    def test_juri_back_heavy_kick_blocks_between_hits(self):
        from mai_combat import mai_strike_guard
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=171,blocked_move=677)
            s["p2"].update(id=16,x=1.49*side,move=677)
            for frame in (10,13,17,18,20):
                s["p2"]["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
            s["p2"]["move_frame"]=21
            self.assertIsNone(mai_strike_guard(s))

    def test_mai_mirror_throw_on_walk_wakeup_and_first_contact(self):
        from mai_combat import throw_response,throw_defense_result
        for side in (-1,1):
            s=sample()
            s["p1"].update(id=28,move=5)
            s["p2"].update(id=28,x=.994*side,move=715,move_frame=0)
            self.assertEqual(options(s,"react"),{"break_throw":1})
            s["p1"].update(move=341,move_frame=27,margin=30,throw_invuln=3)
            s["p2"].update(x=.7*side,move_frame=1)
            self.assertEqual(throw_response(s),"break_throw")
            s["p1"]["margin"]=40
            self.assertIsNone(throw_response(s))
            s["p1"].update(move=726,move_frame=0)
            s["p2"].update(move=725,move_frame=0)
            self.assertEqual(throw_response(s),"break_throw")
            s["p2"]["move_frame"]=101
            self.assertIsNone(throw_response(s))
        events=[[0,726,725,0,0,10000],[2,351,725,0,0,8800]]
        self.assertEqual(throw_defense_result("break_throw",events,28),"普通投命中")

    def test_di_armor_does_not_confirm_a_special_cancel(self):
        from mai_combat import impact_response
        s=sample()
        s["p1"].update(move=5,drive=2.4,sa=0)
        s["p2"].update(id=28,x=1.21,move=9,sa=2)
        r=AssistRoute("intercept",s)
        r.step(s)
        hit=finish(s,320,0)
        hit["p1"].update(move=623,move_frame=6,combo=1,stop=8)
        hit["p2"].update(move=855,move_frame=0)
        self.assertFalse(r.starter_contact(hit))
        self.assertNotIn("special",r.step(hit))
        self.assertIsNone(r.confirmed)
        self.assertEqual(impact_response(hit),"counter_di")
        hit["p2"].update(move=857)
        self.assertFalse(r.starter_contact(hit))
        hit["p2"].update(move=205,hitstun=18)
        self.assertTrue(r.starter_contact(hit))

    def test_mai_mirror_guard_and_rush_cover(self):
        from mai_combat import RUSH_OPENERS,recovery_guard
        s=sample()
        s["p1"].update(id=28,move=5,drive=5)
        s["p2"].update(id=28,move=623,move_frame=1,x=1.75)
        self.assertEqual(options(s,"react"),{"guard":1})
        s["p2"].update(move=651,x=1.25,move_frame=16)
        self.assertEqual(options(s,"react"),{"stand_guard":1})
        self.assertEqual(recovery_guard(s),("left",))
        s["p2"].update(move=13,move_frame=0,x=1.82)
        self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(s,"react")))
        s["fan_in_flight"]=True
        self.assertIn("rush",options(s,"react"))

    def test_mirror_near_full_super_poke_spacing_and_punish(self):
        from mai_combat import check_approach, poke_window
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=9,x=6.6*side)
            s["p2"].update(id=28,move=9,x=5.2*side,move_frame=6,sa=3,input_bits=4)
            s["approaching"]=True
            self.assertIsNone(check_approach(s))
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            s["p2"].update(x=5.4*side,sa=2.9985)
            self.assertFalse(poke_window(s,"after_block"))
            s["p2"]["x"]=5.3*side
            self.assertTrue(poke_window(s,"react"))
            s["p2"].update(x=5.4*side,sa=1)
            self.assertTrue(poke_window(s,"react"))
            s["p2"]["sa"]=3
            s["fan_in_flight"]=True
            self.assertTrue(poke_window(s,"react"))
            s["fan_in_flight"]=False
            s["p2"].update(move=623,move_frame=15,margin=28)
            s["known_normal"]=True
            self.assertTrue(poke_window(s,"punish"))

    def test_mirror_jump_medium_landing_into_crouching_light(self):
        from mai_combat import mai_strike_guard
        s=sample()
        s["p1"].update(move=154,blocked_move=633,blockstun=9)
        s["p2"].update(id=28,move=635,move_frame=0,x=.71)
        self.assertEqual(options(s,"after_block"),{"guard":1})
        s["p1"]["blockstun"]=2
        s["p2"].update(move=620,move_frame=3,x=.83)
        self.assertEqual(options(s,"after_block"),{"guard":1})
        s["p2"].update(move=633,y=.6)
        self.assertIsNone(mai_strike_guard(s))
        s["p2"].update(move=651,move_frame=4,y=0)
        self.assertEqual(mai_strike_guard(s),"stand_guard")

    def test_wall_burnout_buffers_sa2_between_blockstun_and_di(self):
        for side,back in ((1,"right"),(-1,"left")):
            s=sample()
            s.update(burnout=True,read_lag_frames=0)
            s["p1"].update(move=125,blockstun=4,sa=2.6,drive=4.64,x=7.65*side)
            s["p2"].update(id=6,move=855,move_frame=17,x=6.44*side)
            self.assertEqual(options(s,"after_block"),{"impact_sa2":1})
            self.assertEqual(inputs("impact_sa2","left" if side==1 else "right")[0][0],
                             (back,"heavy","special"))
            for change in ({"blockstun":9},{"hitstun":6},{"sa":1.99},{"move":337},{"y":.5}):
                blocked=copy.deepcopy(s)
                blocked["p1"].update(change)
                self.assertNotIn("impact_sa2",options(blocked,"after_block"))
            s["read_lag_frames"]=6
            self.assertNotIn("impact_sa2",options(s,"after_block"))

    def test_corner_meter_burnout_walk_and_charged_punch(self):
        from mai_combat import combo_funded,contact_parry,reclaim_space,check_approach
        for side in (-1,1):
            s=sample()
            s["p1"].update(x=7.6*side,move=5,drive=3.8)
            s["p2"].update(id=6,x=5.8*side,move=5,move_frame=8,input_bits=6)
            self.assertFalse(combo_funded(s,3))
            self.assertTrue(combo_funded(s,3,True))
            s["burnout"]=True
            s["p1"]["move"]=516
            self.assertTrue(reclaim_space(s))
            self.assertFalse(combo_funded(s,3,True))
            s["p2"].update(move=930,move_frame=1)
            self.assertFalse(reclaim_space(s))
            s["p1"].update(move=171,drive=.89)
            s["p2"].update(move=638,move_frame=10)
            s["burnout"]=False
            self.assertEqual(contact_parry(s),"timed_parry")
            s["p2"]["move"]=637
            self.assertIsNone(contact_parry(s))
            s["p2"].update(move=9,move_frame=0,x=6.55*side)
            s["approaching"]=True
            self.assertIsNone(check_approach(s))

    def test_matchup_frames_and_directional_parry(self):
        from mai_combat import contact_parry,NORMALS
        self.assertGreaterEqual(len({key[0] for key in NORMALS}),31)
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=5,drive=1.6)
        s["p2"].update(id=6,move=631,move_frame=5,x=1.2)
        book.observe(s)
        self.assertEqual(contact_parry(s),"timed_parry_low")
        self.assertEqual(options(s,"react"),{"timed_parry_low":1})
        self.assertEqual(inputs("timed_parry_low","right")[0][0],("left","down","parry"))
        s["p2"].update(move=613,move_frame=6)
        self.assertEqual(contact_parry(s),"timed_parry")
        s["p1"]["blockstun"]=4
        self.assertIsNone(contact_parry(s))
        for _ in range(4):
            book.learn_parry_delay(s,[[13,5],[14,489]])
        self.assertEqual(list(book.parry_delays),[4]*4)

    def test_rush_overhead_and_block(self):
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=5,drive=4)
            s["p2"].update(move=5,x=2*side,input_bits=2)
            self.assertIn("rush_overhead",options(s,"react"))
            r=AssistRoute("rush_overhead",s)
            dash=copy.deepcopy(s)
            dash["p1"].update(move=760,move_frame=12)
            dash["p2"]["x"]=side*.9
            self.assertEqual(r.step(dash),("right" if side==1 else "left","medium"))
            block=copy.deepcopy(dash)
            block["p2"]["blocks"]+=1
            self.assertIsNone(r.step(block))
            r=AssistRoute("rush_overhead",s)
            r.step(dash)
            hit=finish(dash,600,0)
            hit["p1"].update(move=651,move_frame=20,margin=24,combo=1)
            hit["p2"].update(hitstun=12,move=200)
            self.assertEqual(r.step(hit),("assist","medium"))

    def test_impact_and_parry_event_evidence(self):
        from mai_combat import impact_response,raw_impact_window
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=5,x=5.8,drive=4)
        s["p2"].update(id=6,move=930,move_frame=10,margin=70,x=7.4,drive=0)
        self.assertTrue(raw_impact_window(s))
        self.assertEqual(options(s,"react"),{"raw_di":1})
        s["p2"]["blockstun"]=4
        self.assertFalse(raw_impact_window(s))
        s["p1"].update(x=0,sa=1,drive=.2)
        s["p2"].update(move=855,x=.7,move_frame=5,blockstun=0)
        self.assertEqual(impact_response(s),"impact_sa1")
        book.observe(s)
        s=finish(s,0,0)
        s["p1"].update(move=485,perfect_contact=True,move_frame=1,margin=24)
        s["p2"].update(move=615,move_frame=13,margin=41)
        book.observe(s)
        self.assertEqual(book.context(s),("parry_punish",615))
        book.observe(copy.deepcopy(s))
        s=finish(s,0,0)
        s["p1"].update(move=855,perfect_contact=False)
        s["p2"].update(move=293)
        book.observe(s)
        self.assertEqual([x[0] for x in book.db.execute("SELECT event FROM system_events ORDER BY frame")],
                         ["perfect_parry","wall_stun"])

    def test_corner_spacing_advance_then_hit_confirm_either_side(self):
        from mai_combat import check_approach
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        for side in (-1,1):
            s=sample()
            s["p1"].update(x=7*side,move=5)
            s["p2"].update(id=6,x=5.0*side,move=9,move_frame=5,input_bits=8)
            self.assertEqual(options(s,"react"),{"corner_advance":1})
            for dist,action,keys in ((1.40,"heavy",("assist","heavy")),(1.2,"intercept",("down","medium")),
                                     (.88,"quick_punish",("down","light"))):
                s["p2"]["x"]=(7-dist)*side
                phase,_=book.context(s)
                self.assertEqual(phase,"approach_check")
                self.assertEqual(options(s,phase),{action:1})
                self.assertEqual(AssistRoute(action,s,phase).step(s),keys)
            s["p1"]["blockstun"]=12
            self.assertIsNone(check_approach(s))
            s["p1"]["blockstun"]=0
            s["p2"].update(move=930,move_frame=0)
            self.assertEqual(options(s,"react"),{"jump_grab":1})

    def test_stop_backing_up_before_corner_on_either_side(self):
        from mai_combat import cornered,hold_ground,reclaim_space
        for side in (1,-1):
            s=sample()
            s["p1"].update(x=5.86*side,move=13)
            s["p2"].update(id=6,x=3.61*side,move=9,move_frame=8,input_bits=8)
            self.assertFalse(cornered(s))
            self.assertEqual(options(s,"react"),{"corner_advance":1})
            s["p2"]["x"]=4.0*side
            self.assertFalse(reclaim_space(s))
            self.assertNotIn("stand_guard",options(s,"react"))
            s["p2"].update(move=604,move_frame=15,margin=29,x=3.1*side)
            self.assertEqual(options(s,"react"),{"corner_advance":1})
            s["p2"].update(move=37,y=.5)
            self.assertFalse(hold_ground(s))
            self.assertFalse(reclaim_space(s))
            s["p2"].update(id=28,move=651,move_frame=4,y=0)
            self.assertFalse(hold_ground(s))
            s["p2"].update(x=7.8*side,move=9)
            self.assertFalse(hold_ground(s))

    def test_rush_back_heavy_float_uses_target_combo_after_contact(self):
        from mai_combat import DriveExtension
        s=sample()
        s["p1"].update(move=643,move_frame=7,combo=2)
        s["p2"].update(move=268,y=.3)
        route=DriveExtension(s,"punish")
        route.enter("back_heavy",s)
        self.assertEqual(route.step(s),())
        self.assertEqual(route.stage,"back_heavy")
        s["p1"]["combo"]+=1
        self.assertEqual(route.step(s),())
        s["frame"]+=1
        self.assertEqual(route.step(s),("heavy",))
        s["p1"]["move"]=5
        self.assertEqual(route.step(s),())
        s["p1"].update(x=6.1,move=645,combo=4,margin=60,move_frame=57)
        s["p2"].update(x=6.9,y=.4)
        self.assertEqual(route.step(s),("heavy","special"))

    def test_grounded_forced_stand_and_second_confirmed_drive_spend(self):
        from mai_combat import DriveExtension
        for side in (-1,1):
            back="left" if side==1 else "right"
            s=sample()
            s["p1"].update(move=643,combo=1,move_frame=7,margin=25,sa=3)
            s["p2"].update(x=.70*side,y=0,move=268,hitstun=32)
            route=DriveExtension(s,"react")
            route.enter("back_heavy",s)
            s["p1"]["combo"]=2
            self.assertEqual(route.step(s),())
            self.assertEqual(route.stage,"back_heavy")
            s["p1"]["move_frame"]=21
            self.assertEqual(route.step(s),("assist","medium"))
            s["p1"].update(move=616,move_frame=5,drive=4)
            self.assertEqual(route.step(s),())
            s["p1"]["combo"]=3
            od=copy.deepcopy(route)
            self.assertEqual(route.step(s),("parry",))
            s["p1"]["drive"]=2.6
            self.assertEqual(od.step(s),(back,"assist","special"))
            for move,hits,mf,drive,expected in (
                    (761,3,1,0,()),(761,3,7,0,(back,"heavy")),
                    (643,4,21,0,("assist","medium")),(616,5,5,0,("down",))):
                s["frame"]+=6
                s["p1"].update(move=move,combo=hits,move_frame=mf,drive=drive)
                s["burnout"]=True
                self.assertEqual(route.step(s),expected)

    def test_zangief_pushback_chooses_second_kick_on_contact(self):
        from mai_combat import DriveExtension
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=761,combo=1)
            s["p2"].update(id=6,x=.86*side,y=0,move=268,hitstun=32)
            r=DriveExtension(s,"react")
            r.enter("back_heavy",s)
            s["p1"].update(move=643,move_frame=7,combo=2)
            self.assertEqual(r.step(s),())
            s["frame"]+=14
            s["p1"]["move_frame"]=8
            self.assertEqual(r.step(s),("heavy",))
            self.assertEqual(r.stage,"target_combo")

    def test_sparse_history_spends_od_on_available_super_confirm(self):
        s=sample()
        s["p1"].update(move=5,drive=4.1,sa=2.2,flames=0)
        s["p2"].update(id=6,move=5,x=.9)
        r=AssistRoute("intercept",s,prefer_drive=None)
        r.step(s)
        hit=finish(s,500,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(r.step(hit),("left","assist","special"))
        self.assertEqual(r.branch,"od_juggle")

    def test_burnout_requires_repeated_same_starter_kill_damage(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=5,drive=1.79,sa=.8,flames=0)
        s["p2"].update(id=6,move=5,x=1.1)
        def event(move,hits,life):
            return [0,move,268,1.79,.8,10000,life,0,0,hits]
        trace=[event(623,1,9500),event(643,2,9100),event(645,3,8248),
               event(5,0,8248),event(605,1,7000)]
        def choice(life):
            start=copy.deepcopy(s)
            start["p2"]["life"]=life+500
            route=AssistRoute("intercept",start,prefer_drive=False,rush_damage=book.rush_damage)
            route.step(start)
            hit=finish(start,500,0)
            hit["p1"].update(move=623,combo=1)
            return route.step(hit)
        for count in range(2):
            self.assertEqual(choice(1200),("left","special"))
            book.learn_rush_damage(6,s,trace)
        self.assertEqual(choice(1252),("parry",))
        self.assertEqual(choice(1253),("left","special"))
        s["burnout"]=True
        self.assertEqual(choice(1200),("left","special"))

    def test_super_meter_gained_on_link_and_short_gauge_sa2(self):
        from mai_combat import DriveExtension
        s=sample()
        s["p1"].update(move=5,sa=2.1755,drive=1.806,flames=0)
        s["p2"].update(move=5,x=.882)
        route=AssistRoute("intercept",s)
        route.step(s)
        hit=finish(s,600,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(route.step(hit),("left","heavy","special"))
        s["p1"].update(move=616,combo=2,drive=.4,sa=.99)
        linked=DriveExtension(s,"react")
        linked.enter("medium",s)
        s["p1"].update(combo=3,sa=1.01)
        self.assertEqual(linked.step(s),("heavy","special"))

    def test_od_super_motion_on_both_sides_and_shortcut_if_frames_skipped(self):
        from mai_combat import DriveExtension
        for side in (1,-1):
            for meter,button in ((2,"medium"),(3,"heavy")):
                s=sample()
                s["p2"]["x"]=side*.9
                toward="right" if side==1 else "left"
                back="left" if side==1 else "right"
                direction=toward if meter==2 else back
                s["p1"].update(move=1028,sa=meter,combo=3)
                r=DriveExtension(s,"react")
                r.enter("ryuuenbu",s)
                r.medium_hits=1
                late=copy.deepcopy(r)
                for mf,expected in ((34,("down",)),(34,("down",)),(35,("down",direction)),
                                    (37,(direction,)),(38,("down",)),(40,("down",direction)),
                                    (41,(direction,button))):
                    s["frame"]+=1
                    s["p1"]["move_frame"]=mf
                    self.assertEqual(r.step(s),expected)
                self.assertEqual(r.step(s),(direction,button))
                prefix=(back,) if meter==2 else ("down",)
                self.assertEqual(late.step(s),(*prefix,"heavy","special"))

    def test_long_spd_punish_uses_meterless_motion_or_od_into_sa3(self):
        for sign in (-1,1):
            s=sample()
            s["p1"].update(move=5,drive=0,sa=0)
            s["p2"].update(id=6,move=940,move_frame=11,margin=60,x=sign)
            route=AssistRoute("heavy",s,"punish")
            self.assertEqual(route.step(s),("assist","heavy"))
            hit=finish(s,900,0)
            hit["p1"].update(move=605,combo=1,move_frame=8)
            hit["p2"].update(move=202,hitstun=25)
            back="left" if sign==1 else "right"
            self.assertEqual(route.step(hit),("down",))
            for keys in (("down",back),(back,"heavy")):
                hit["frame"]+=1
                self.assertEqual(route.step(hit),keys)
            s["p1"].update(drive=2.6,sa=3)
            route=AssistRoute("heavy",s,"punish")
            route.step(s)
            hit["p1"].update(drive=2.6,sa=3)
            self.assertEqual(route.step(hit),(back,"assist","special"))
            hit["frame"]+=1
            hit["p1"].update(move=1028,move_frame=42,combo=4,drive=2)
            self.assertEqual(route.step(hit),("down","heavy","special"))

    def test_block_contact_learned_halfway_through_guard(self):
        from mai_combat import startup_check
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        def event(frame,move,blocks):
            return [frame,5,move,6,0,10000,10000,blocks,0,0,None,
                    {"target_frame":12,"gap":.8,"target_y":0}]
        for i in range(4):
            f=i*40
            book.learn_block_frames(6,[event(f,9,0),event(f+5,615,0),event(f+6,615,1)])
        s=sample()
        s["p1"]["move"]=5
        s["p2"].update(id=6,move=615,move_frame=0,x=.8)
        book.observe(s)
        self.assertEqual(startup_check(s),"interrupt_jab")
        self.assertEqual(book.precise_contacts[(6,615)],(4,11))

    def test_zangief_corner_check_requires_forward_walk(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,x=-7*side,move_frame=0)
            b.update(id=m.ZANGIEF_ID,move_frame=5)
            for move,distance in ((5,1.4),(13,.99),(5,1.31)):
                b.update(move=move,x=a["x"]+side*distance)
                for recent_approach in (False,True):
                    s["approaching"]=recent_approach
                    self.assertIsNone(m.check_approach(s))
                    self.assertFalse({"heavy","intercept"} & options(s,"react").keys())
            b.update(move=9)
            self.assertEqual(m.check_approach(s),"intercept")
            b.update(move=617,move_frame=0)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_zangief_low_checks_forward_walk_before_inputs_take_effect(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,x=-6.62*side)
            b.update(id=6,move=5,move_frame=7,input_bits=10 if side==1 else 6,x=a["x"]+side*1.814)
            self.assertFalse(m.reclaim_space(s))
            b["x"]=a["x"]+side*2
            self.assertTrue(m.reclaim_space(s))
            a["move"]=9
            b.update(move=627,move_frame=0,x=a["x"]+side*1.802)
            self.assertEqual(options(s,"react"),{"guard":1})

    def test_zangief_running_grab_landing_punish_rechecks_window_and_side(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=39,move_frame=0,margin=3,x=-6.61*side)
            b.update(id=6,move=923,move_frame=47,margin=70,x=a["x"]-.7*side)
            self.assertEqual(options(s,"punish"),{"heavy":1})
            self.assertIsNotNone(AssistRoute("heavy",s,"punish").step(s))
            for field,value in (("move_frame",17),("move_frame",68),("full_invuln",1),("x",a["x"]-1.6*side)):
                original=b.get(field,0)
                b[field]=value
                self.assertIsNone(punish_action(s,False))
                b[field]=original
            a.update(move=37,y=.3)
            self.assertIsNone(punish_action(s,False))

    def test_zangief_rush_throw_wakeup_timing_and_tech(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=5)
        b.update(id=6,move=340,move_frame=7,margin=30,x=1.75)
        self.assertFalse(m.raw_rush_allowed(s,"rush_throw"))
        b["move_frame"]=1
        self.assertTrue(m.raw_rush_allowed(s,"rush_throw"))
        a.update(move=760)
        b.update(move=717,move_frame=0,x=.86)
        self.assertEqual(options(s,"react"),{"break_throw":1})
        a.update(move=736)
        b.update(move=735,move_frame=0,x=1.53)
        self.assertTrue(throw_window(s))
        b.update(id=13)
        self.assertFalse(throw_window(s))

    def test_zangief_blocked_poke_tracks_incoming_spd_until_contact(self):
        s=sample()
        s["p1"].update(move=623,move_frame=25,margin=28)
        s["p2"].update(id=6,move=930,move_frame=3,x=1.674,blocked_move=623)
        route=AssistRoute("intercept",s)
        route.outcome="blocked"
        self.assertTrue(route.awaiting_block_punish(s))
        s["p1"]["move_frame"]=28
        self.assertFalse(route.awaiting_block_punish(s))

    def test_zangief_running_grab_jump_window(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5)
            b.update(id=6,move=923,move_frame=2,x=1.814*side)
            self.assertEqual(options(s,"react"),{"jump_grab":1})
            a["blockstun"]=8
            self.assertGreater(inputs("jump_grab","right",s)[0][1],8)
            b["move_frame"]=17
            self.assertIsNone(m.throw_response(s))
            a.update(blockstun=0,move=13)
            self.assertEqual(m.throw_response(s),"jump_grab")
            for field,value in (("move",605),("move",33),("y",.2),("stop",4),("hitstun",1)):
                original=a[field]
                a[field]=value
                self.assertIsNone(m.throw_response(s))
                a[field]=original
            b["move_frame"]=22
            self.assertIsNone(m.throw_response(s))
            b.update(move_frame=2,x=2.2*side)
            self.assertIsNone(m.throw_response(s))

    def test_zangief_converging_walks_wait_through_the_grab_start(self):
        import mai_combat as m
        for side in (-1,1):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=9,x=-6.426*side,move_frame=5)
            b.update(id=6,move=9,x=a["x"]+1.362*side,move_frame=13)
            for move in (9,5,5,13,945):
                s=copy.deepcopy(s)
                s["frame"]+=1
                s["p2"].update(move=move,move_frame=0)
                book.observe(s)
                expected="jump_grab" if move==945 else "guard"
                self.assertEqual(options(s,"approach_check"),{expected:1})
            s=copy.deepcopy(s)
            s["frame"]+=1
            s["p2"].update(move=945,move_frame=45,margin=61)
            book.observe(s)
            self.assertEqual(options(s,"punish"),{"heavy":1})

    def test_zangief_guard_distance_and_short_blocked_recovery(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            for move,x,reach in ((600,-3.225,1.934),(627,-6.56,1.664)):
                a.update(move=13,x=side*x)
                b.update(id=6,move=move,move_frame=0,x=a["x"]+side*reach)
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(m.recovery_guard(s),("left" if side==1 else "right","down"))
                b["move_frame"]=12
                self.assertIsNone(m.mai_strike_guard(s))
            a.update(move=175,blocked_move=682,blockstun=16,drive=4)
            b.update(move=682,move_frame=17,margin=33,x=a["x"]+side*.94)
            self.assertEqual(options(s,"after_block"),{"guard":1})

    def test_zangief_jump_result_distinguishes_input_prejump_air_and_catch(self):
        from mai_combat import throw_defense_result
        def result(*rows):
            return throw_defense_result("jump_grab",[[0,a,b,4,0,10000,10000,0,0,0,0,y,f] for a,b,y,f in rows],6)
        self.assertIn("未確認",result((5,930,0,1)))
        self.assertIn("已進入起跳",result((33,930,0,4)))
        self.assertIn("抓空",result((36,930,.6,10)))
        self.assertIn("騰空",result((36,923,.6,22)))
        self.assertIn("命中",result((33,930,0,3),(932,931,0,0)))
        self.assertIn("命中",result((927,926,0,0)))

    def test_zangief_approach_heavy_waits_for_the_incoming_normal(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,move_frame=1,x=-6.36*side)
            b.update(id=m.ZANGIEF_ID,x=a["x"]+1.40*side,move=9,move_frame=4)
            s["approaching"]=True
            self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),3)
            a["move_frame"]=3  # The successful heavy in round 412.
            self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),0)
            a["move"]=9
            b.update(move=5,input_bits=10 if side==1 else 6)
            self.assertEqual(m.opener_watch_frames(s,"heavy","approach_check"),4)
            self.assertEqual(m.opener_watch_frames(s,"heavy","punish"),0)
            for move in (621,627):
                b.update(move=move,move_frame=0)
                self.assertEqual(options(s,"react"),{"guard":1})

    def test_zangief_power_stomp_crouch_guard_ends_after_active_frames(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            s["p1"].update(move=9)
            b=s["p2"]
            b.update(id=m.ZANGIEF_ID,move=678,x=side*1.58)
            for frame in (0,8,10):
                b["move_frame"]=frame
                self.assertEqual(options(s,"react"),{"guard":1})
                self.assertEqual(m.recovery_guard(s),("left" if side==1 else "right","down"))
            b["move_frame"]=11
            self.assertIsNone(m.mai_strike_guard(s))
            b.update(move_frame=0,x=2*side)
            self.assertIsNone(m.mai_strike_guard(s))

    def test_zangief_blocked_crouching_mp_keeps_drive(self):
        import mai_combat as m
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=175,x=-6.90,blockstun=18,stop=11,drive=3.82,blocked_move=621)
        b.update(id=m.ZANGIEF_ID,move=621,move_frame=7,margin=26,stop=11,x=-5.58)
        self.assertEqual(options(s,"after_block"),{"guard":1})
        a.update(blockstun=0,stop=0,move=5)
        b.update(stop=0,move_frame=4)
        s["known_normal"]=True
        self.assertEqual(options(s,"react"),{"timed_parry":1})

    def test_zangief_wakeup_throw_accounts_for_remaining_protection(self):
        import mai_combat as m
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=340,move_frame=27,margin=30,throw_invuln=3)
            b.update(id=m.ZANGIEF_ID,move=712,move_frame=1,x=.86*side)
            self.assertEqual(options(s,"react"),{"break_throw":1})
            a["throw_invuln"]=4
            self.assertFalse(throw_window(s))
            a.update(throw_invuln=3,move_frame=26)
            self.assertFalse(throw_window(s))
            a["move_frame"]=27
            b["x"]=.95*side
            self.assertFalse(throw_window(s))
            a.update(move=729)
            b.update(move=728,move_frame=0,x=1.53*side)
            self.assertTrue(throw_window(s))
            b["move_frame"]=9
            self.assertFalse(throw_window(s))

    def test_zangief_spd_escape_and_whiff_on_either_side(self):
        from mai_combat import SPD_START,throw_response
        for side in (-1,1):
            for move in SPD_START:
                s=sample()
                s["p1"].update(move=512,blockstun=2)
                s["p2"].update(id=6,move=move,move_frame=1,margin=61,x=side*1.69)
                self.assertEqual(options(s,"react"),{"jump_grab":1})
                s["p1"].update(move=623,margin=26,move_frame=1,blockstun=0)
                self.assertIsNone(throw_response(s))
                s["p1"].update(move=5)
                s["p2"].update(move_frame=8,x=side*.96)
                self.assertIsNone(throw_response(s))
                self.assertEqual(options(s,"punish"),{"heavy":1})
                s["p2"]["move"]=move+1
                self.assertIsNone(punish_action(s,False))
                s["p2"].update(move=move,move_frame=1,id=13)
                self.assertIsNone(throw_response(s))

    def test_zangief_spacing_and_command_grab_outcome(self):
        from mai_combat import throw_defense_result
        s=sample()
        s["p1"]["move"]=5
        s["p2"].update(id=6,move=9,x=1.3)
        self.assertEqual(options(s,"react"),{"stand_guard":1})
        s["p1"]["x"]=7
        s["p2"]["x"]=5.7
        self.assertEqual(options(s,"react"),{"intercept":1})
        s["p1"]["x"]=0
        s["p2"].update(move=5,x=3.1,move_frame=15)
        self.assertIn("fan",options(s,"react"))
        self.assertNotIn("od_fan",options(s,"react"))
        def event(a,b,height,mf):
            return [0,a,b,4,0,9500,8000,0,0,0,0,height,mf]
        self.assertEqual(throw_defense_result("jump_grab",[event(932,933,0,0)],6),"螺旋打樁機命中")
        self.assertEqual(throw_defense_result("jump_grab",[event(36,930,.6,12)],6),"觀測到舞跳起、螺旋打樁機抓空")
        self.assertIn("未確認",throw_defense_result("jump_grab",[event(5,930,0,2)],6))

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_zangief_spd_while_guarding_sends_jump_immediately(self):
        import mai_trainer as trainer
        start=sample()
        start["p1"]["move"]=5
        start["p2"].update(id=6,move=9,x=-1.84)
        grab=copy.deepcopy(start)
        grab["frame"]+=1
        grab["p2"].update(move=930,move_frame=0,margin=61)
        feed,keys,hotkeys=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[start,copy.deepcopy(start),grab]
        hotkeys.poll.side_effect=[True]+[False]*12
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(trainer,"ROOT",Path(folder)),
              patch.object(trainer,"game_window",return_value=77),
              patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
              patch.object(trainer,"Keyboard",return_value=keys),patch("builtins.print")):
            with self.assertRaises(StopIteration):
                trainer.train_combat({"keys":{}},hotkeys,feed)
        self.assertEqual([c.args for c in keys.set.call_args_list[:2]],[(("right",),),(("up",),)])

    @unittest.skipUnless(sys.platform=="win32","Windows telemetry reader")
    def test_zangief_feed_counts_missing_publications_once_per_frame(self):
        from mai_trainer import MemoryFeed
        with tempfile.TemporaryDirectory() as folder:
            feed=MemoryFeed(Path(folder))
            feed.path.parent.mkdir(parents=True)
            raw=sample()
            raw.update(status="ready",version=7)
            raw["p1"]["id"]=28
            raw["p2"]["id"]=6
            for frame,round_id,missing in ((20,1,None),(22,1,1),(22,1,1),(23,1,0),(40,2,None)):
                raw.update(frame=frame,round=round_id)
                feed.path.write_text(json.dumps(raw),encoding="utf8")
                self.assertEqual(feed.snapshot()["skipped_feed_frames"],missing)

    @unittest.skipUnless(sys.platform=="win32","Windows telemetry reader")
    def test_p2_feed_controls_mai_and_records_cpu_damage(self):
        from mai_combat import forward
        from mai_trainer import MemoryFeed, FeedUnavailable
        with tempfile.TemporaryDirectory() as folder:
            feed=MemoryFeed(Path(folder),2)
            feed.path.parent.mkdir(parents=True)
            raw=sample()
            raw.update(status="ready",version=6)
            raw["p1"].update(id=13,input_bits=64,full_invuln=2,x=-1)
            raw["p2"].update(id=28,input_bits=8,flame_style=2,x=1)
            feed.path.write_text(json.dumps(raw),encoding="utf8")
            s=feed.snapshot()
            self.assertEqual((s["mai_seat"],s["p2"]["id"],s["p2"]["input_bits"],s["p2"]["full_invuln"]),(2,13,64,2))
            self.assertEqual((forward(s),s["x1"],s["p1"]["flame_style"]),("left",1,2))
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            book.observe(s)
            # Raw slot 1 loses the round. Slot 2 (Mai) takes 400 damage.
            end=finish(raw,400,10000)
            end["p2"]["x"]=-2
            feed.path.write_text(json.dumps(end),encoding="utf8")
            final=feed.snapshot()
            self.assertEqual((forward(final),final["hp1"],final["hp2"]),("right",.96,0))
            book.observe(final)
            self.assertEqual(book.db.execute("SELECT opponent,dealt,taken,result FROM rounds").fetchone(),(13,10000,400,"win"))
            raw.update(version=5)
            feed.path.write_text(json.dumps(raw),encoding="utf8")
            with self.assertRaises(FeedUnavailable):
                feed.snapshot()
            raw["p1"]["id"]=28
            feed.path.write_text(json.dumps(raw),encoding="utf8")
            self.assertEqual(MemoryFeed(Path(folder)).snapshot()["mai_seat"],1)

    def test_rush_approach_rechecks_after_freeze_on_both_sides(self):
        from mai_combat import rush_check
        for sign in (1,-1):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(id=13,move=740,move_frame=10,x=sign*1.754)
            book.observe(s)
            for frame,x in ((11,1.754),(12,1.652)):
                s=copy.deepcopy(s)
                s["frame"]+=1
                s["p2"].update(move_frame=frame,x=sign*x)
                book.observe(s)
                if frame==11:
                    self.assertIsNone(rush_check(s))
            phase=book.context(s)[0]
            self.assertEqual(options(s,phase),{"intercept":1})
            self.assertEqual(AssistRoute("intercept",s,phase).step(s),("down","medium"))
            s["read_lag_frames"]=3
            self.assertIsNone(rush_check(s))
            s["read_lag_frames"]=0
            s["p2"].update(move=739,x=sign*.75,move_frame=0)
            s["rush_path"]="rush_cancel"
            self.assertEqual(rush_check(s),"quick_punish")
            s["p1"]["blockstun"]=6
            self.assertIsNone(rush_check(s))

    def test_turn_after_second_blocked_rush_normal(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=181,blocked_move=609,blockstun=2)
        s["p2"].update(id=13,move=609,margin=18,move_frame=13,x=.71)
        s.update(rush_path="rush_cancel/629/609",recent_block=True)
        self.assertEqual(book.context(s),("take_turn",609))
        self.assertEqual(options(s,"take_turn"),{"quick_punish":1})
        self.assertIsNone(punish_action(s,True))
        s["rush_path"]="rush_cancel/609"
        self.assertNotEqual(book.context(s)[0],"take_turn")

    def test_rush_mix_low_confirms_and_throw_waits_for_vulnerability(self):
        from mai_combat import RUSH_OPENERS
        for sign in (1,-1):
            start=sample()
            start["p1"].update(move=5,drive=4,sa=0)
            start["p2"].update(move=5,x=2*sign,input_bits=2)
            self.assertTrue(set(RUSH_OPENERS)<=options(start,"react").keys())
            s=copy.deepcopy(start)
            s["p1"].update(move=760,move_frame=16,margin=45)
            s["p2"].update(x=sign*1.24,blocks=1)
            low=AssistRoute("rush_low",start)
            self.assertEqual(low.step(s),("down","medium"))
            hit=finish(s,500,0)
            hit["p1"].update(move=623,combo=1,drive=2.4)
            self.assertEqual(low.step(hit),("left" if sign==1 else "right","special"))
            self.assertEqual((low.peak,low.hit_damage),(1,500))
            blocked=copy.deepcopy(s)
            blocked["p2"]["blocks"]+=1
            other=AssistRoute("rush_low",start)
            other.step(s)
            self.assertIsNone(other.step(blocked))
            throw=AssistRoute("rush_throw",start)
            toward="right" if sign==1 else "left"
            self.assertEqual(throw.step(s),(toward,))
            s["p2"].update(x=sign*.73,throw_invuln=2)
            self.assertEqual(throw.step(s),(toward,))
            s["p2"]["throw_invuln"]=0
            self.assertEqual(throw.step(s),("throw",))
            s["frame"]+=3
            self.assertIsNone(throw.step(s))
            start["p1"]["drive"]=2.4
            self.assertTrue(set(RUSH_OPENERS).isdisjoint(options(start,"react")))

    def test_recorded_startups_account_for_input_travel(self):
        from mai_combat import startup_check
        s=sample()
        s["p1"].update(move=5,sa=0)
        for move,frame,x in ((634,1,.98),(668,5,1.32),(615,0,1.30),(637,0,1.32)):
            s["p2"].update(id=13,move=move,move_frame=frame,x=x)
            self.assertIsNone(startup_check(s))
        s["p2"].update(move=667,move_frame=3,x=1.34)
        self.assertEqual(startup_check(s),"intercept")
        s["read_lag_frames"]=12
        self.assertIsNone(startup_check(s))

    def test_fan_exposure_and_knockdown_cover(self):
        from mai_combat import FAN_ACTIONS
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"]["move"]=s["p2"]["move"]=1
        s["p2"]["x"]=4.6
        self.assertTrue(set(FAN_ACTIONS).isdisjoint(options(s,"react")))
        s["p1"]["move"]=9
        s["p2"].update(id=13,move=5,move_frame=0,x=3.29)
        self.assertNotIn("held_fan",options(s,"fan_setup"))
        s["p2"].update(move=13,move_frame=10,x=2.95)
        self.assertNotIn("held_fan",options(s,"after_block"))
        s["p2"].update(move=959,x=4.6)
        book.observe(s)
        s=finish(s,0,0)
        s["p2"].update(move=5,move_frame=15)
        book.observe(s)
        self.assertTrue(set(FAN_ACTIONS).isdisjoint(options(s,"react")))
        s["frame"]+=41
        book.observe(s)
        self.assertIn("double_fan",options(s,"react"))
        s["p2"].update(move=340,move_frame=10,margin=50,x=2.8)
        self.assertIn("held_fan",options(s,"fan_setup"))
        self.assertNotIn("double_fan",options(s,"fan_setup"))
        s["p2"]["margin"]=70
        self.assertIn("double_fan",options(s,"fan_setup"))

    def test_jump_warning_waits_for_direction_and_clear_airborne_window(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        for sign in (1,-1):
            s=sample()
            s["p1"]["move"]=9
            s["p2"].update(move=5,x=1.2*sign,input_bits=1)
            book.observe(s)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            s=finish(s,0,0)
            s["p2"].update(move=36,move_frame=8,y=1.2)
            book.observe(s)
            self.assertEqual(options(s,"react"),{"anti_air":1})
            s=copy.deepcopy(s)
            s["frame"]+=1
            s["p2"]["x"]=1.3*sign
            book.observe(s)
            self.assertEqual(options(s,"react"),{"stand_guard":1})
            book.pause()

    def test_drive_reserve_inside_assist_charge_and_cancel(self):
        from mai_combat import DriveExtension
        s=sample()
        s["p1"].update(move=5,drive=2.37,sa=0)
        s["p2"].update(move=5)
        route=AssistRoute("medium",s)
        self.assertEqual(route.step(s),("assist","medium"))
        hit=finish(s,500,0)
        hit["p1"].update(move=616,combo=1)
        self.assertEqual(route.step(hit),("left","special"))
        extension=DriveExtension(hit,"react")
        self.assertIsNone(extension.step(hit))
        hit["p1"]["drive"]=0
        self.assertIsNone(extension.step(hit))
        hit["p1"]["drive"]=4.5
        self.assertEqual(extension.step(hit),("parry",))
        hit["p1"]["drive"]=3.49
        extension.enter("od",hit)
        self.assertEqual(extension.step(hit),("left","assist","special"))
        hit["burnout"]=True
        self.assertIsNone(extension.step(hit))
        s["p1"].update(x=7,blockstun=10)
        s["p2"].update(move=623,x=6,move_frame=8,margin=27)
        self.assertNotIn("drive_reversal",options(s,"after_block"))

    def test_input_edge_needs_consistent_early_examples_and_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"inputs.sqlite3"
            book=Notebook(path)
            s=sample()
            s["p1"].update(move=5,sa=0)
            s["p2"].update(id=13,move=5,input_bits=0,x=.86)
            def observe(move,bits):
                nonlocal s
                s=copy.deepcopy(s)
                s["frame"]+=1
                s["p2"].update(move=move,input_bits=bits,move_frame=0)
                book.observe(s)
            try:
                for index in range(6):
                    observe(5,0)
                    observe(5,32)
                    self.assertTrue(s["pending_input"])
                    self.assertIsNone(s["predicted_startup"])
                    observe(904,32)
                book.pause()
                book.db.close()
                book=Notebook(path)
                observe(5,0)
                observe(5,32)
                self.assertEqual(book.context(s),("input_check",904))
                self.assertEqual(options(s,"input_check"),{"quick_punish":1})
                self.assertEqual(AssistRoute("quick_punish",s,"input_check").step(s),("down","light"))
                for _ in range(4):
                    observe(5,32)
                observe(5,0)
                observe(5,32)
                self.assertIsNone(s["predicted_startup"])
                self.assertEqual(options(s,"react"),{"bait_guard":1})
            finally:
                book.db.close()

    def test_other_fighters_need_repeated_inputs_and_measured_contact_to_preempt(self):
        from mai_combat import startup_check
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["p1"].update(move=5,sa=0)
        s["p2"].update(id=6,move=5,input_bits=0,x=.8)
        def observe(move,bits):
            nonlocal s
            s=copy.deepcopy(s)
            s["frame"]+=1
            s["p2"].update(move=move,input_bits=bits,move_frame=0)
            book.observe(s)
        for _ in range(6):
            observe(5,0)
            observe(5,32)
            observe(615,32)
        observe(5,0)
        observe(5,32)
        self.assertFalse(s["pending_input"])
        observe(615,32)
        for _ in range(4):
            start=copy.deepcopy(s)
            frame=start["frame"]
            before=[frame+12,5,615,6,0,10000,10000,0,0,0,None,{"target_frame":12}]
            hit=[frame+13,200,615,6,0,9400,10000,0,0,0]
            book.learn_contact(start,[before,hit])
            observe(5,0)
            observe(5,32)
            observe(615,32)
        observe(5,0)
        observe(5,32)
        self.assertEqual(book.context(s),("input_check",615))
        self.assertEqual(startup_check(s),"interrupt_jab")
        s["read_lag_frames"]=10
        self.assertIsNone(startup_check(s))
        s["p2"]["id"]=2
        observe(5,0)
        observe(5,32)
        self.assertFalse(s["pending_input"])

    def test_special_startup_rush_range_and_invulnerability(self):
        from mai_combat import startup_check,startup_interrupted
        s=sample()
        s["p1"].update(move=512,blockstun=1,sa=0)
        s["p2"].update(id=13,move=925,move_frame=1,x=1.03)
        s["rush_path"]="rush_cancel/925"
        self.assertEqual(startup_check(s),"medium")
        self.assertEqual(options(s,"startup_check"),{"medium":1})
        s["p2"]["full_invuln"]=3
        self.assertIsNone(startup_check(s))
        s["p2"].update(full_invuln=0,move_frame=10)
        self.assertIsNone(startup_check(s))
        s["p2"].update(move=615,move_frame=0,x=.9)
        s["p1"]["hitstun"]=10
        self.assertIsNone(startup_check(s))
        first=[10,613,925,3,0,10000,10000,0,0,0,0,{"target_frame":5}]
        hit=[11,613,201,3,0,10000,9700,0,0,1,0,{}]
        self.assertTrue(startup_interrupted(925,[first,hit]))
        self.assertFalse(startup_interrupted(925,[first[:11],hit]))
        first[-1]["target_frame"]=13
        self.assertFalse(startup_interrupted(925,[first,hit]))

    def test_startup_interrupt_report_uses_opponents_own_frames(self):
        from mai_combat import startup_interrupted
        first=[10,613,605,3,0,10000,10000,0,0,0,0,{"target_frame":3}]
        hit=[11,613,201,3,0,10000,9700,0,0,1,0,{}]
        self.assertTrue(startup_interrupted(605,[first,hit],fighter=28))
        self.assertFalse(startup_interrupted(605,[first,hit],fighter=999))
        first[-1]["target_frame"]=7
        self.assertFalse(startup_interrupted(605,[first,hit],fighter=28))

    def test_round_transition_and_missed_ko_reset(self):
        db=Notebook(":memory:")
        self.addCleanup(db.db.close)
        s=sample()
        db.observe(s)
        damaged=finish(s,1550,2400)
        db.observe(damaged)
        cut=copy.deepcopy(damaged)
        cut["p1"]["move"],cut["p2"]["move"]=419,405
        db.observe(cut)
        db.observe(cut)
        self.assertIsNone(db.round_id)
        fresh=sample()
        fresh["frame"]=cut["frame"]+20
        fresh["p1"]["move"]=fresh["p2"]["move"]=1
        db.observe(fresh)
        rid=db.round_id
        db.observe(fresh)
        self.assertEqual(db.round_id,rid)
        damaged=finish(fresh,1000,500)
        db.observe(damaged)
        restarted=copy.deepcopy(fresh)
        restarted["frame"]=damaged["frame"]+10
        db.observe(restarted)
        self.assertNotEqual(db.round_id,rid)
        self.assertEqual(db.db.execute("SELECT result,dealt,taken FROM rounds ORDER BY id").fetchall(),
                         [("win",1550,2400),("interrupted",1000,500),("open",0,0)])

    def test_paired_result_poses_require_versus_and_close_only_once(self):
        from mai_combat import round_pose_result
        for side,opponent,result in (("p1","p2","win"),("p2","p1","loss")):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            book.observe(s)
            cut=finish(s,9700,2640)
            cut[side]["move"]=417
            self.assertIsNone(round_pose_result(cut))
            cut[opponent]["move"]=405
            self.assertIsNone(round_pose_result(dict(cut,mode=2)))
            book.observe(cut)
            book.observe(cut)
            cut[opponent]["move"]=7
            book.observe(cut)
            self.assertEqual(book.db.execute("SELECT result,dealt,taken FROM rounds").fetchall(),
                             [(result,9700,2640)])

    def test_result_win_pose_with_idle_opponent(self):
        from mai_combat import round_pose_result
        s=sample()
        for winner,loser,result in (("p1","p2","win"),("p2","p1","loss")):
            s[winner]["move"]=412
            s[loser]["move"]=1
            self.assertIsNone(round_pose_result(s))
            s[loser]["move"]=7
            self.assertIsNone(round_pose_result(dict(s,mode=2)))
            self.assertEqual(round_pose_result(s),result)

    def test_flame_knockdown_ends_without_rising_attack(self):
        s=sample()
        s["p1"].update(move=9,flames=2,drive=1,sa=.5)
        s["p2"].update(move=9,x=1.18)
        route=AssistRoute("intercept",s,prefer_drive=False)
        route.step(s)
        hit=finish(s,600,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(route.step(hit),("down",))
        launch=finish(hit,600,0)
        launch["p1"].update(move=1032,combo=3,move_frame=26,margin=44,flames=1)
        self.assertEqual(route.step(launch),())
        for t in (40,43,44):
            launch["frame"]+=3
            launch["p1"]["move_frame"]=t
            self.assertEqual(route.step(launch),())
        self.assertEqual(route.extension.stage,"done")
        self.assertEqual(route.hit_damage,1200)

    def test_rush_parry_variant_and_diagnostic(self):
        s=sample()
        s["p1"].update(move=5)
        s["p2"].update(move=5,x=2)
        route=AssistRoute("rush",s)
        self.assertEqual(route.step(s),("parry",))
        p=copy.deepcopy(s)
        p["p1"].update(move=489)
        p["frame"]+=4
        self.assertEqual(route.step(p),("right","parry"))
        self.assertEqual(route.classify([[0,5,5],[4,489,5]]),"rush_no_dash")
        self.assertEqual(route.classify([[0,5,5],[4,760,5]]),"rush_no_attack")
        p["p2"]["move"]=33
        self.assertIsNone(route.step(p))

    def test_near_aki_forward_walk_and_knockdown(self):
        s=sample()
        s["p1"].update(move=9,sa=0)
        s["p2"].update(id=13,move=9,move_frame=3,x=1.08)
        s["approaching"]=True
        self.assertEqual(options(s,"react"),{"bait_guard":1})
        s["p2"].update(move=344,margin=30,move_frame=8,x=.7)
        self.assertTrue({"medium","install","intercept","light","heavy"}.isdisjoint(options(s,"react")))

    def test_corner_throw_rechecks_range_wakeup_and_sides(self):
        for side in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,x=side*7.5)
            b.update(move=5,x=side*6.42)
            self.assertEqual(options(s,"react"),{"walk_throw":1})
            route=WalkThrow(s)
            toward="right" if side<0 else "left"
            back="left" if side<0 else "right"
            self.assertEqual(route.step(s),(toward,))
            changed=copy.deepcopy(s)
            changed["p2"].update(move=623,move_frame=2)
            self.assertIsNone(route.step(changed))
            b.update(x=side*6.75,move=340,move_frame=12,margin=18,throw_invuln=2)
            self.assertNotIn("throw",route.step(s))
            b.update(move=5,throw_invuln=0)
            self.assertEqual(options(s,"react"),{"back_throw":1})
            self.assertEqual(route.step(s),(back,"throw"))
            s["rush_path"]="rush_raw"
            self.assertNotIn("back_throw",options(s,"rush_raw"))

    def test_corner_escape_requires_knockdown_or_clear_jump(self):
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=9,x=-7,sa=0)
        b.update(move=340,x=-4.8,move_frame=12,margin=35)
        self.assertEqual(options(s,"react"),{"corner_advance":1})
        b["move_frame"]=30
        self.assertNotIn("corner_advance",options(s,"react"))
        b.update(move=37,x=-6.6,y=2)
        self.assertEqual(options(s,"react"),{"walk_under":1})
        b["move"]=654
        self.assertNotIn("walk_under",options(s,"react"))
        b.update(move=37,y=.6)
        self.assertNotIn("walk_under",options(s,"react"))

    def test_aki_command_throw_startup_and_whiff_are_distinct(self):
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=175,blockstun=1)
            b.update(id=13,move=1000,move_frame=4,margin=80,x=side*1.72)
            self.assertEqual(options(s,"after_block"),{"jump_grab":1})
            self.assertEqual(inputs("jump_grab","right")[0][0],("up",))
            a["hitstun"]=8
            self.assertNotIn("jump_grab",options(s,"react"))
            a.update(hitstun=0,blockstun=0,move=5)
            b.update(move_frame=26,x=.95*side)
            self.assertEqual(options(s,"punish"),{"medium":1})
            b.update(x=1.75*side)
            self.assertEqual(options(s,"react"),{"walk":1})
            b.update(id=28,move_frame=4)
            self.assertNotIn("jump_grab",options(s,"react"))

    def test_throw_parry_and_tick_throw_use_real_range(self):
        for side in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=9)
            b.update(id=13,move=489,move_frame=2,margin=33,x=side*.77)
            self.assertEqual(options(s,"react"),{"throw":1})
            b["x"]=side*.91
            self.assertEqual(options(s,"react"),{"walk_throw":1})
            route=WalkThrow(s)
            self.assertNotIn("throw",route.step(s))
            close=copy.deepcopy(s)
            close["p2"]["x"]=side*.77
            self.assertIn("throw",route.step(close))
            b.update(move=160,x=side*.77,blockstun=0)
            self.assertIn("throw",options(s,"after_our_blocked_hit"))
            b["throw_invuln"]=1
            self.assertNotIn("throw",options(s,"after_our_blocked_hit"))

    def test_defensive_throw_outcomes_require_game_confirmation(self):
        from mai_combat import throw_defense_result
        def event(p1,p2,y,frame):
            return [0,p1,p2,4,0,9000,9000,0,0,0,0,y,frame]
        start=event(5,1000,0,4)
        air=event(36,1000,1.0,24)
        recovery=event(36,1000,.9,27)
        self.assertEqual(throw_defense_result("jump_grab",[start,air,recovery]),"確認跳開指令投")
        self.assertNotEqual(throw_defense_result("jump_grab",[start,recovery]),"確認跳開指令投")
        self.assertEqual(throw_defense_result("jump_grab",[start,event(1002,1001,0,0)]),"指令投命中")
        self.assertEqual(throw_defense_result("break_throw",[event(721,720,0,0),event(320,321,0,0)]),"確認拆投")

    @unittest.skipUnless(sys.platform=="win32","Windows keyboard runner")
    def test_guard_hands_off_to_punish_and_records_damage_once(self):
        import mai_trainer as trainer
        windup=sample()
        windup["p1"].update(move=13)
        windup["p2"].update(id=13,life=480,hp=.048,move=957,move_frame=48,margin=67,x=.953,y=.3)
        window=copy.deepcopy(windup)
        window["frame"]+=2
        window["p2"].update(move_frame=50,y=.078)
        ko=finish(window,480,0)
        ko["p1"].update(move=616,combo=1)
        feed,keys,hotkeys=Mock(),Mock(),Mock()
        keys.held=set()
        feed.snapshot.side_effect=[windup,copy.deepcopy(windup),window,ko]
        hotkeys.poll.side_effect=[True]+[False]*16
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(trainer,"ROOT",Path(folder)),
              patch.object(trainer,"game_window",return_value=77),
              patch.object(trainer.user32,"GetForegroundWindow",return_value=77),
              patch.object(trainer,"Keyboard",return_value=keys), patch("builtins.print")):
            with self.assertRaises(StopIteration):
                trainer.train_combat({"keys":{}},hotkeys,feed)
            with closing(sqlite3.connect(Path(folder)/"mai_training.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT action,dealt FROM exchanges ORDER BY id").fetchall(),
                                 [("stand_guard",0),("medium",480)])
                self.assertEqual(db.execute("SELECT confirmed_damage FROM combo_routes").fetchall(),[(480,)])
            self.assertEqual([c.args for c in keys.set.call_args_list[:2]],[(("left",),),(("assist","medium"),)])

    def test_aki_whiff_block_and_short_buffer(self):
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=13,sa=0)
        b.update(id=13,move=957,move_frame=50,margin=67,x=.953,y=.078)
        self.assertEqual(punish_action(s,False),"medium")
        self.assertEqual(AssistRoute("medium",s,"punish").step(s),("assist","medium"))
        b["move_frame"]=45
        self.assertIsNone(punish_action(s,False))
        b.update(move_frame=62,y=0)
        a.update(blocked_move=957,blockstun=2)
        s["recent_block"]=True
        self.assertIsNone(punish_action(s,True))
        self.assertEqual(options(s,"after_block"),{"guard":1})
        b.update(move=606,move_frame=29,margin=35,x=.97)
        a["blocked_move"]=606
        self.assertEqual(punish_action(s,True),"quick_punish")
        route=AssistRoute("quick_punish",s,"punish")
        self.assertEqual(route.step(s),("down","light"))
        hit=finish(s,300,0)
        hit["p1"].update(move=613,combo=1,blockstun=0)
        self.assertEqual(route.step(hit),("down","left","special"))
        s["rush_path"]="rush_raw/606"
        self.assertIsNone(punish_action(s,True))
        self.assertNotIn("quick_punish",options(s,s["rush_path"]))
        a.update(blockstun=0)
        b.update(move=929,move_frame=18,margin=49,x=1.4)
        self.assertEqual(punish_action(s,False),"heavy")
        self.assertEqual(AssistRoute("heavy",s,"punish").step(s),("assist","heavy"))

    def test_corner_space_rush_reversal_and_unsafe_pokes(self):
        for sign in (-1,1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=9,x=7*sign,drive=4)
            b.update(id=13,move=13,x=4.2*sign)
            self.assertEqual(options(s,"react"),{"walk":1})
            b.update(move=34,y=0)
            self.assertNotIn("fan",options(s,"react"))
            b.update(move=623,x=5.9*sign,move_frame=8,margin=27)
            a.update(blockstun=10)
            s["rush_path"]="rush_raw/623"
            self.assertIn("drive_reversal",options(s,s["rush_path"]))
            a["drive"]=1.79
            self.assertNotIn("drive_reversal",options(s,s["rush_path"]))
            s["rush_path"]=None
            a.update(move=516,blockstun=0)
            b.update(move=9,move_frame=4)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            a.update(move=9)
            b.update(move=715,x=6.01*sign,move_frame=1)
            self.assertTrue(throw_window(s))
            a.update(move=482,move_frame=11,margin=33)
            self.assertFalse(throw_window(s))

    def test_rush_ids_and_low_overhead_on_both_sides(self):
        for sign in (-1,1):
            book=Notebook(":memory:")
            s=sample()
            s["p1"].update(move=9)
            s["p2"].update(id=13,x=sign*.73,move=740,move_frame=1)
            book.observe(s)
            phase,_=book.context(s)
            self.assertEqual(phase,"rush_raw")
            self.assertIn("interrupt_jab",options(s,phase))
            cancel=finish(s,0,0)
            cancel["p1"]["blockstun"]=6
            cancel["p2"].update(move=739,move_frame=0)
            book.observe(cancel)
            self.assertEqual(book.context(cancel)[0],"rush_cancel")
            self.assertEqual(options(cancel,"rush_cancel"),{"guard":1})
            for move,expected in ((634,"guard"),(667,"stand_guard")):
                follow=finish(cancel,0,0)
                follow["p2"].update(move=move,move_frame=3)
                book.observe(follow)
                phase,_=book.context(follow)
                self.assertTrue(phase.endswith("/"+str(move)))
                self.assertEqual(options(follow,phase),{expected:1})
                cancel=follow
            mirror=finish(cancel,0,0)
            mirror["p2"].update(id=28,move=740)
            book.observe(mirror)
            self.assertIsNone(mirror["rush_path"])
            mirror=finish(mirror,0,0)
            mirror["p2"].update(move=761)
            book.observe(mirror)
            self.assertEqual(mirror["rush_path"],"rush_cancel")
            book.db.close()

    def test_rush_gap_is_learned_per_string_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"rush.sqlite3"
            book=Notebook(path)
            for rep in range(4):
                s=sample()
                s["frame"]+=rep*100
                s["p1"].update(move=9)
                s["p2"].update(id=13,x=.70,move=740,move_frame=5)
                book.observe(s)
                attack=finish(s,0,0)
                attack["p2"].update(move=667,move_frame=2)
                book.observe(attack)
                phase=book.context(attack)[0]
                self.assertEqual(options(attack,phase),{"quick_punish":1})
                self.assertEqual(attack["rush_to_contact"]>0,rep>=3)
                contact=finish(attack,0,0)
                contact["p1"].update(blocks=1,blockstun=13)
                contact["p2"].update(move_frame=24)
                book.observe(contact)
                book.observe(contact)
                self.assertNotIn("interrupt_jab",options(contact,phase))
                if rep==2:
                    book.db.close()
                    book=Notebook(path)
            self.assertEqual(book.db.execute("SELECT seen,contacts,earliest FROM rush_attacks").fetchall(),[(4,4,24)])
            book.db.close()

    def test_counter_di_recovery_and_low_drive_confirm(self):
        book=Notebook(":memory:")
        s=sample()
        s["p1"].update(move=856,move_frame=63,margin=65,combo=1,drive=4.5)
        s["p2"].update(id=13,x=.889,move=276,hitstun=13,combo=1)
        book.observe(s)
        phase,_=book.context(s)
        self.assertEqual((phase,options(s,phase)),("punish",{"medium":1}))
        route=AssistRoute("medium",s,phase)
        self.assertEqual(route.step(s),("assist","medium"))
        hit=finish(s,500,0)
        hit["p1"].update(move=616,combo=2,move_frame=6,margin=24)
        self.assertEqual(route.step(hit),("parry",))
        self.assertEqual((route.peak,route.hit_damage),(2,500))
        s=sample()
        s["p1"].update(move=9,drive=1.7,sa=2)
        s["p2"].update(x=1.1,move=9)
        route=AssistRoute("intercept",s)
        route.step(s)
        hit=finish(s,500,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(route.step(hit),("left","heavy","special"))
        s["p1"].update(sa=.5,drive=3.5)
        route=AssistRoute("intercept",s)
        route.step(s)
        hit=finish(s,500,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(route.step(hit),("left","special"))
        self.assertEqual(route.branch,"short")
        s["p1"]["drive"]=4
        route=AssistRoute("intercept",s)
        route.step(s)
        hit=finish(s,500,0)
        hit["p1"].update(move=623,combo=1)
        self.assertEqual(route.step(hit),("parry",))
        self.assertEqual(route.branch,"drive")
        book.db.close()

    def test_counter_impact_on_both_sides_and_resource_fallback(self):
        s=sample()
        for side in (-1,1):
            a,b=s["p1"],s["p2"]
            a.update(move=5,x=7*side,drive=3,sa=0,hitstun=0)
            b.update(move=855,move_frame=14,x=5.8*side)
            self.assertEqual(options(s,"react"),{"counter_di":1})
            a["drive"]=0.9
            self.assertEqual(options(s,"react"),{"impact_parry":1})
            s["burnout"]=True
            self.assertEqual(options(s,"react"),{"jump_over_di":1})
            s["burnout"]=False
            a["hitstun"]=4
            self.assertNotIn("counter_di",options(s,"react"))
            a.update(hitstun=0,drive=4)
            b["move_frame"]=27
            self.assertNotIn("counter_di",options(s,"react"))

    def test_punish_recovery_windows_and_crumple(self):
        with tempfile.TemporaryDirectory() as folder:
            book=Notebook(Path(folder)/"sample.db")
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=5,sa=0)
            b.update(move=715,move_frame=14,margin=32)
            book.observe(s)
            self.assertEqual(book.context(s),("punish",715))
            self.assertEqual(options(s,"punish"),{"heavy":1})
            b.update(move=623,move_frame=20,margin=30,x=1.15)
            self.assertEqual(options(s,"punish"),{"intercept":1})
            self.assertEqual(AssistRoute("intercept",s,"punish").step(s),("down","medium"))
            b.update(move=623,move_frame=25,margin=28)
            self.assertNotEqual(book.context(s)[0],"punish")
            b.update(move=210,x=.7,hitstun=18)
            a["combo"]=1
            s["di_followup"]=True
            self.assertEqual(options(s,"punish"),{"heavy":1})
            route=AssistRoute("heavy",s,"punish")
            self.assertEqual(route.step(s),("assist","heavy"))
            hit=finish(s,800,0)
            hit["p1"].update(move=605,combo=2)
            route.step(hit)
            self.assertEqual(route.outcome,"confirmed")
            book.db.close()

    def test_bad_poke_history_is_specific_and_guard_is_brief(self):
        with tempfile.TemporaryDirectory() as folder:
            book=Notebook(Path(folder)/"sample.db")
            s=sample()
            s["p1"].update(move=5)
            s["p2"].update(move=9,x=1.29,move_frame=5)
            book.learn_poke(s,"interrupted",1300)
            book.learn_poke(s,"interrupted",1300)
            book.observe(s)
            self.assertEqual(options(s,"react"),{"bait_guard":1})
            book.last_bait=s["frame"]
            book.observe(s)
            self.assertIn("intercept",options(s,"react"))
            s["p2"]["id"]+=1
            book.observe(s)
            self.assertIn("intercept",options(s,"react"))
            book.db.close()

    def test_intercept_hits_and_block_end(self):
        for side in (1,-1):
            start = sample()
            start["p1"].update(move=9,sa=1,drive=2)
            start["p2"].update(x=1.12*side,move=9)
            start["approaching"] = True
            self.assertEqual(options(start,"react"),{"intercept":1})
            route = AssistRoute("intercept",start)
            self.assertEqual(route.step(start),("down","medium"))
            blocked = finish(start,0,0)
            blocked["p2"]["blocks"] = 1
            self.assertIsNone(route.step(blocked))
            route = AssistRoute("intercept",start)
            route.step(start)
            hit = finish(start,500,0)
            hit["p1"].update(move=623,combo=1)
            self.assertEqual(route.step(hit),("left" if side==1 else "right","special"))
            self.assertEqual(route.hit_damage,500)

    def test_walk_in_throw_checks_actual_range_and_stun(self):
        start = sample()
        start["p1"]["move"] = 9
        start["p2"].update(move=160,x=.92,blockstun=5)
        route = WalkThrow(start)
        self.assertEqual(route.step(start),("right",))
        close = copy.deepcopy(start)
        close["frame"] += 4
        close["p2"]["x"] = .71
        self.assertNotIn("throw",route.step(close))
        close["p2"].update(blockstun=0,throw_invuln=1)
        self.assertNotIn("throw",route.step(close))
        close["p2"]["throw_invuln"] = 0
        self.assertEqual(route.step(close),("throw",))
        close["p2"]["move"] = 629
        self.assertIsNone(WalkThrow(start).step(close))
        close["p2"].update(move=9,x=-.7)
        self.assertIsNone(WalkThrow(start).step(close))
        self.assertEqual(throw_result([[1,717,9,6,0,9000,9000],[3,730,731,6,0,9000,7800]],True),"摔中")
        self.assertEqual(throw_result([[1,730,731,6,0,9000,9000],[3,321,320,6,0,9000,9000]],True),"投技被拆")

    def test_learn_interrupt_from_same_move_and_fighter(self):
        start = sample()
        start["p1"].update(move=5,sa=0)
        start["p2"].update(id=99,move=615,move_frame=0)
        with tempfile.TemporaryDirectory() as folder:
            book = Notebook(Path(folder)/"test.sqlite3")
            for _ in range(4):
                book.learn_contact(start,[[10,5,615,6,0,9000,9000,0],[18,200,615,6,0,8400,9000,0]])
            book.observe(start)
            self.assertEqual(options(start,"react"),{"interrupt_jab":1})
            later = copy.deepcopy(start)
            later["p2"]["move_frame"] = 4
            book.observe(later)
            self.assertNotIn("interrupt_jab",options(later,"react"))
            book.db.close()

    def test_response_changes_with_observed_matchup_damage(self):
        with tempfile.TemporaryDirectory() as folder:
            book = Notebook(Path(folder)/"test.sqlite3")
            s = sample()
            s["p2"].update(id=13,move=929,move_frame=9)
            book.observe(s)
            def weights(snapshot):
                with patch("mai_combat.random.random",return_value=.9), patch("mai_combat.random.choices") as draw:
                    book.choose(snapshot,"react",929,{})
                    args,kwargs = draw.call_args
                    return dict(zip(args[0],kwargs["weights"]))
            baseline = weights(s)
            for _ in range(5):
                book.record(book.round_id,s,finish(s,0,1200),"guard","react",929,[[10,600,929,6,3]])
            self.assertLess(weights(s)["guard"],baseline["guard"])
            other = copy.deepcopy(s)
            other["p2"]["id"] = 1
            self.assertEqual(weights(other),baseline)
            book.db.close()

    def test_learning_and_flawless_rounds(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"test.sqlite3"
            book = Notebook(path)
            s = sample()
            book.observe(s)
            book.observe(finish(s,10000,0))
            # First observed round is partial, even if both started at full HP.
            self.assertIsNone(book.db.execute("SELECT flawless FROM rounds").fetchone()[0])
            s["round"] += 1
            s["p2"]["lost"] = 10000
            book.observe(s)
            rid = book.round_id
            end = finish(s,10000,0)
            book.observe(end)
            book.record(rid,s,end,"light","after_block",600,[[15,600,601,6,3]])
            self.assertEqual(book.db.execute("SELECT dealt,taken,flawless FROM rounds WHERE id=?", (rid,)).fetchone(),
                             (10000,0,1))
            s["round"] += 1
            s["p2"]["lost"] += 10000
            book.observe(s)
            rid = book.round_id
            end = finish(s,500,500)
            end["p1"].update(blocks=1,blocked_move=605)
            book.observe(end)
            self.assertEqual(book.context(end),("after_block",605))
            book.record(rid,s,end,"guard","react",600,[[15,600,601,6,3]])
            self.assertLess(book.db.execute("SELECT reward FROM exchanges WHERE action='guard'").fetchone()[0],0)
            book.pause()
            book.db.close()
            reopened = Notebook(path)
            with patch("mai_combat.random.random",return_value=.5):
                self.assertIn(reopened.choose(s,"react",600,{}),options(s,"react"))
            self.assertEqual(reopened.db.execute("SELECT SUM(taken) FROM rounds").fetchone()[0],500)
            reopened.db.close()

    def test_spacing_meter_and_inputs(self):
        s=sample()
        s["p2"].update(x=4.5,move=1)
        self.assertTrue({"fan","held_fan","od_fan"} <= options(s,"react").keys())
        self.assertNotIn("rush",options(s,"react"))
        s["p2"]["x"] = 1.8
        self.assertIn("rush",options(s,"fan_pressure"))
        self.assertNotIn("throw",options(s,"react"))
        s["p1"].update(drive=0,sa=0)
        self.assertTrue({"rush","od_fan"}.isdisjoint(options(s,"react")))
        s["p2"]["x"]=.7
        self.assertTrue({"sa1","sa2","sa3","parry"}.isdisjoint(options(s,"react")))
        s["p1"].update(sa=2)
        s["p2"].update(move=616,move_frame=22,margin=42)
        self.assertIn("sa2",options(s,"after_block"))
        self.assertNotIn("sa3",options(s,"after_block"))
        self.assertIn((("right","heavy","special"),3),inputs("sa2","left"))
        self.assertIn("rush",options(dict(s,p1=dict(s["p1"],move=9,drive=4),
                                            p2=dict(s["p2"],move=5,x=1.8)),"react"))

    def test_fan_start_spacing_drive_and_danger(self):
        s=sample()
        s["p1"].update(move=5,drive=4)
        s["p2"].update(move=5,x=4.5)
        self.assertIn("double_fan",options(s,"fan_setup"))
        s["p1"]["drive"]=3.9
        self.assertNotIn("double_fan",options(s,"fan_setup"))
        self.assertIn("held_fan",options(s,"fan_setup"))
        s["p1"]["drive"]=4
        for change in ({"approaching":True},{"burnout":True},{"fan_in_flight":True}):
            self.assertNotIn("double_fan",options(dict(s,**change),"fan_setup"))
        s["p2"].update(move=34,y=.4)
        self.assertNotIn("double_fan",options(s,"fan_setup"))
        self.assertIsNone(FanCast("double_fan").step(s))

    def test_fan_input_waits_for_actual_cast_and_releases_in_game_frames(self):
        for action,move,release,buttons in (
                ("double_fan",906,48,("assist","special")),("double_fan",956,48,("assist","special")),
                ("held_fan",904,32,("special",)),("fan",904,3,("special",)),("od_fan",906,3,("assist","special"))):
            for side in (1,-1):
                with self.subTest(action=action,move=move,side=side):
                    s=sample()
                    s["p1"]["move"]=s["p2"]["move"]=5
                    s["p2"]["x"]=3.2*side
                    cast=FanCast(action)
                    self.assertEqual(cast.step(s),())
                    s["frame"]+=2
                    self.assertEqual(cast.step(s),buttons)
                    s["p1"].update(move=move,move_frame=1)
                    s["frame"]+=1
                    self.assertEqual(cast.step(s),buttons)
                    if release>3:
                        s["p1"]["move_frame"]=release-1
                        s["frame"]+=release
                        self.assertEqual(cast.step(s),buttons)
                    s["frame"]+=2
                    s["p1"]["move_frame"]=release
                    self.assertIsNone(cast.step(s))
        cast=FanCast("double_fan")
        s["p1"].update(move=5)
        cast.step(s)
        s["frame"]+=2
        cast.step(s)
        s["frame"]+=12
        self.assertIsNone(cast.step(s))

    def test_cover_advances_then_responds_to_block_hit_and_expiry(self):
        for on_block in (True,False):
            book=Notebook(":memory:")
            self.addCleanup(book.db.close)
            s=sample()
            s["p1"]["move"]=s["p2"]["move"]=5
            s["p2"]["x"]=3.2
            book.observe(s)
            book.fan_request=("double_fan",s["frame"])
            s=finish(s,0,0)
            s["p1"].update(move=906,move_frame=1,margin=58)
            book.observe(s)
            s=finish(s,0,0)
            s["p1"]["move"]=5
            s["p2"]["x"]=2.1
            book.observe(s)
            self.assertEqual(book.context(s)[0],"fan_follow")
            self.assertEqual(set(options(s,"fan_follow")),{"walk","stand_guard"})
            s=finish(s,0 if on_block else 300,0)
            if on_block:
                s["p2"].update(blocks=1,blockstun=8,move=175)
            else:
                s["p1"]["combo"]=1
                s["p2"].update(move=201,hitstun=12,x=.89)
            book.observe(s)
            phase=book.context(s)[0]
            self.assertEqual(phase,"fan_pressure" if on_block else "fan_hit")
            if on_block:
                self.assertIn("rush",options(s,phase))
            else:
                self.assertEqual(options(s,phase),{"medium":1})
                route=AssistRoute("medium",s,phase)
                self.assertIn("medium",route.step(s))
                early=finish(s,300,0)
                early["p1"].update(combo=2,move=616,move_frame=1)
                route.step(early)
                early["p1"]["move_frame"]=5
                route.step(early)
                self.assertIsNone(route.confirmed)
                hit=finish(early,500,0)
                hit["p1"].update(combo=3,move_frame=6)
                route.step(hit)
                self.assertIsNotNone(route.confirmed)
            s=finish(s,0,0)
            s["frame"]+=50
            book.observe(s)
            self.assertFalse(s["fan_in_flight"])
            self.assertNotIn(book.context(s)[0],("fan_hit","fan_pressure","fan_follow"))

    def test_level_four_aki_approach_and_throw(self):
        s = sample()
        s["p1"].update(move=9)
        for move,frame,distance in ((637,3,1.84),(900,23,1.95),(929,9,0.70)):
            s["p2"].update(move=move,move_frame=frame,x=distance)
            self.assertTrue({"walk","throw","rush"}.isdisjoint(options(s,"react")))
        s["p2"].update(move=717,move_frame=1,x=0.7)
        self.assertEqual(options(s,"react"),{"break_throw":1})
        self.assertIn("throw",inputs("break_throw","right")[0][0])
        s["p1"].update(move=725,move_frame=0,margin=145)
        s["p2"].update(move=724,move_frame=0,x=1.0)
        self.assertTrue(locked(s))
        self.assertTrue(throw_window(s))
        s["p2"]["move_frame"] = 20
        self.assertFalse(throw_window(s))
        self.assertTrue(locked(s))
        s["p1"].update(move=5)
        self.assertFalse(locked(s))
        s["p1"]["blocked_move"] = 929
        s["p2"].update(move=929,move_frame=30,margin=39,x=0.7)
        self.assertIn("light",options(s,"after_block"))
        self.assertNotIn("heavy",options(s,"after_block"))

    def test_aki_jump_ins_and_neutral_parry_on_both_sides(self):
        s = sample()
        s["p1"].update(move=9)
        for side in (1,-1):
            for move,distance,height,frame in ((652,1.71,2.11,0),(655,1.45,1.94,0),(957,.66,1.61,33)):
                s["p2"].update(move=move,x=distance*side,y=height,move_frame=frame)
                for phase in ("react","fan_pressure"):
                    choices = options(s,phase)
                    self.assertTrue({"walk","rush","parry","fan"}.isdisjoint(choices))
                    if move == 655:
                        self.assertEqual(choices,{"anti_air":1})
                    else:
                        self.assertEqual(choices,{"stand_guard":1})
        s["p2"].update(move=5,x=1.34,y=0)
        self.assertNotIn("parry",options(s,"react"))
        s["p1"]["move"] = 482
        s["p2"].update(move=900,move_frame=9)
        self.assertNotIn("parry",options(s,"react"))
        s["p1"]["move"] = 320
        s["p2"].update(move=321,x=2.82)
        self.assertNotIn("fan",options(s,"react"))

    def test_medium_punish_just_outside_throw_range(self):
        s = sample()
        s["p1"].update(move=5,blocked_move=634)
        s["p2"].update(move=634,x=.86,move_frame=23,margin=36)
        self.assertIn("medium",options(s,"after_block"))
        self.assertNotIn("throw",options(s,"after_block"))
        self.assertEqual(AssistRoute("medium",s).step(s),("assist","medium"))
        s["p2"]["x"] = .95
        self.assertIsNone(AssistRoute("medium",s).step(s))

    def test_assist_confirm_and_pushback(self):
        start = sample()
        start["p1"].update(sa=2,drive=3.6)
        route = AssistRoute("medium",start,prefer_drive=False)
        self.assertEqual(route.step(start),("assist","medium"))
        hit = finish(start,500,0)
        hit["p1"].update(move=616,combo=1)
        self.assertEqual(route.step(hit),("assist","medium"))
        follow = finish(hit,1520,0)
        follow["p1"].update(move=1028,combo=4)
        follow["p2"]["x"] = 1.95
        self.assertEqual(route.step(follow),())
        self.assertEqual((route.peak,route.hit_damage),(4,2020))
        follow["p1"]["combo"] = 0
        self.assertIsNone(route.step(follow))
        with tempfile.TemporaryDirectory() as d:
            book = Notebook(Path(d)/"test.sqlite3")
            book.observe(start)
            book.record(book.round_id,start,follow,"medium","react",600,[[10,600,600,6,3]],route)
            self.assertEqual(book.db.execute("SELECT outcome,max_hits,confirmed_damage FROM combo_routes").fetchone(),("confirmed",4,2020))
            book.db.close()

    def test_block_interrupt_and_flame_install(self):
        start = sample()
        start["p1"]["sa"] = 1
        blocked = finish(start,0,0)
        blocked["p2"]["blocks"] = 1
        for state,outcome in ((blocked,"blocked"),(finish(start,0,500),"interrupted")):
            if outcome == "interrupted":
                state["p1"]["hitstun"] = 12
                self.assertNotIn("medium",options(state,"react"))
            route = AssistRoute("medium",start)
            route.step(start)
            self.assertIsNone(route.step(state))
            self.assertEqual(route.outcome,outcome)
        route = AssistRoute("install",start)
        route.step(start)
        hit = finish(start,500,0)
        hit["p1"].update(move=616,combo=1)
        self.assertEqual(route.step(hit),("heavy","special"))
        with tempfile.TemporaryDirectory() as d:
            book = Notebook(Path(d)/"test.sqlite3")
            book.observe(start)
            super_end = finish(hit,800,0)
            super_end["p1"].update(move=1200,move_frame=48,margin=51)
            book.observe(super_end)
            neutral = finish(super_end,0,0)
            neutral["p1"]["move"] = 1
            book.observe(neutral)
            self.assertEqual(neutral["p1"]["flames"],5)
            boosted = finish(neutral,0,0)
            boosted["p1"]["move"] = 950
            book.observe(boosted)
            book.observe(boosted)
            self.assertEqual(boosted["p1"]["flames"],4)
            book.db.close()

    def test_corner_mirrors_and_meter_priority(self):
        s = sample()
        for sign,toward,back in ((1,"left","right"),(-1,"right","left")):
            s["p1"].update(x=7*sign,move=5,drive=4,blockstun=0)
            s["p2"].update(x=6.3*sign,move=13,move_frame=1,margin=40)
            choices = options(s,"react")
            self.assertIn("back_throw",choices)
            self.assertTrue({"retreat","jump_back"}.isdisjoint(choices))
            self.assertEqual(inputs("back_throw",toward)[0][0],(back,"throw"))
            s["p1"]["blockstun"] = 18
            s["p2"]["move"] = 629
            self.assertIn("drive_reversal",options(s,"after_block"))
            self.assertEqual(inputs("drive_reversal",toward)[0][0],(toward,"di"))
            s["p1"]["blockstun"] = 0
            self.assertEqual(options(s,"react"),{"sa3":1})

    def test_super_confirm_and_record(self):
        start = sample()
        start["p1"]["drive"] = 0
        hit = finish(start,500,0)
        hit["p1"].update(move=616,combo=1)
        route = AssistRoute("medium",start)
        route.step(start)
        self.assertEqual(route.step(hit),("down","left","special"))
        hit["p1"].update(move=1012,combo=2,move_frame=10)
        self.assertEqual(route.step(hit),())
        hit["p1"].update(combo=3,move_frame=24)
        self.assertEqual(route.step(hit),("down","heavy","special"))
        hit["frame"] += 4
        self.assertEqual(route.step(hit),("down",))
        with tempfile.TemporaryDirectory() as folder:
            db = Notebook(Path(folder)/"sample.sqlite3")
            db.observe(start)
            for move,meter in ((1233,0),(1237,0),(1200,2),(1233,3)):
                db.record(db.round_id,start,hit,"medium","react",600,
                          [[10,616,600,6,3],[20,move,600,6,meter]],route,True)
            self.assertEqual(db.db.execute("SELECT activated FROM sa3_attempts ORDER BY exchange_id").fetchall(),
                             [(1,),(1,),(0,),(0,)])
            db.db.close()

    def test_drive_combo_and_cinematic_on_both_sides(self):
        for sign,action,starter in ((1,"intercept",623),(-1,"heavy",605)):
            start = sample()
            start["p1"].update(move=9)
            start["p2"].update(move=715,x=sign*(1.1 if action=="intercept" else .6),move_frame=15,margin=50)
            route = AssistRoute(action,start,"punish")
            self.assertIsNotNone(route.step(start))
            back = "left" if sign==1 else "right"
            def step(t,move,hits,lost,move_frame=1,margin=25,stop=0):
                s = finish(start,lost,0)
                s["frame"] = start["frame"]+t
                s["p1"]["drive"] = 4.6 if t<24 else 1.6
                s["p1"].update(move=move,combo=hits,move_frame=move_frame,margin=margin,stop=stop)
                return route.step(s)
            self.assertEqual(step(10,starter,1,500,stop=12),("parry",))
            step(20,starter,1,500,stop=2)
            self.assertEqual(step(24,761,1,500),())
            self.assertEqual(step(30,761,1,500,7),(back,"heavy"))
            self.assertEqual(step(44,643,2,1050),())
            self.assertEqual(step(55,643,2,1050,21),("assist","medium"))
            self.assertEqual(step(65,616,3,1420),("down",))
            self.assertEqual(step(65,616,3,1420),("down",))
            self.assertEqual(step(67,616,3,1420),("down",back))
            self.assertEqual(step(69,616,3,1420),(back,"heavy"))
            self.assertEqual(step(78,1027,3,1420,24),())
            self.assertEqual(step(88,1027,4,1800,23),("down",back,"special"))
            self.assertEqual(step(95,1012,4,1800),())
            self.assertEqual(step(103,1012,5,2050),("down","heavy","special"))
            self.assertEqual(step(125,1233,5,2050),())
            self.assertEqual(step(555,1234,8,4950),())
            self.assertIsNone(step(580,9,0,4950))
            self.assertEqual((route.rush_started,route.peak,route.hit_damage),(True,8,4950))

    def test_raw_rush_requires_dash_range_and_unblocked_heavy(self):
        for sign in (1,-1):
            start = sample()
            start["p1"].update(move=5,sa=0)
            start["p2"].update(x=sign*2,move=5)
            toward,back = ("right","left") if sign==1 else ("left","right")
            self.assertIn("rush",options(start,"react"))
            route = AssistRoute("rush",start)
            s = copy.deepcopy(start)
            self.assertEqual(route.step(s),("parry",))
            s["p1"]["move"]=480
            for dt,expected in ((3,(toward,"parry")),(6,("parry",)),(9,(toward,"parry")),(12,(toward,))):
                s["frame"] = start["frame"]+dt
                self.assertEqual(route.step(s),expected)
            missed = copy.deepcopy(route)
            expired = copy.deepcopy(s)
            expired["frame"]+=21
            self.assertIsNone(missed.step(expired))
            s["p1"].update(move=760,move_frame=7)
            self.assertEqual(route.step(s),(toward,))
            s["p2"]["x"]=sign*.9
            self.assertEqual(route.step(s),(back,"heavy"))
            blocked = copy.deepcopy(s)
            blocked["p2"]["blocks"]+=1
            self.assertIsNone(copy.deepcopy(route).step(blocked))
            hit = finish(s,700,0)
            hit["p1"].update(move=643,move_frame=22,margin=25,combo=1)
            self.assertEqual(route.step(hit),("assist","medium"))
            follow = finish(hit,500,0)
            follow["p1"].update(move=616,combo=2,drive=1.9)
            self.assertEqual(route.step(follow),("down",))
            self.assertEqual((route.branch,route.rush_started,route.hit_damage),("raw_rush",True,1200))

    def test_low_life_confirm_and_flame_stock_change_route(self):
        for distance,sa,drive,life,stock,expected in (
                (1.31,1.9275,5.89,744,0,("left","special")),
                (1.31,1.6,3.2,744,0,("left","special")),
                (.95,1.2,4.1,744,0,("heavy","special")),
                (1.31,2.2,4.1,744,0,("left","heavy","special")),
                (.88,1.1,1.3,3766,0,("heavy","special")),
                (.88,1.1,1.3,3766,4,("down",))):
            s=sample()
            s["p1"].update(move=5,sa=sa,drive=drive,flames=stock)
            s["p2"].update(move=715,move_frame=15,margin=48,x=distance,life=life+600)
            action = "intercept" if distance>1.04 else "medium"
            route=AssistRoute(action,s,"punish",False)
            self.assertIsNotNone(route.step(s))
            hit=finish(s,600,0)
            hit["p1"].update(move=623 if action=="intercept" else 616,combo=1,stop=8)
            self.assertEqual(route.step(hit),expected)
            if expected==("parry",):
                extension=route.extension
                hit["frame"]+=2
                route.step(hit)
                self.assertIs(extension,route.extension)

    def test_sa2_finish_only_in_long_grounded_whiff(self):
        s=sample()
        s["p1"].update(move=5,sa=2.2)
        s["p2"].update(id=13,x=2.1,life=232,move=637,move_frame=18,margin=39)
        self.assertEqual(options(s,"react"),{"sa2":1})
        for change in ({"recent_block":True},{"rush_path":"rush_raw/637"}):
            self.assertNotIn("sa2",options(dict(s,**change),"react"))
        for change in ({"y":.4},{"margin":25},{"move":5},{"move_frame":4}):
            self.assertNotIn("sa2",options(dict(s,p2=dict(s["p2"],**change)),"react"))

    def test_aki_startup_final_block_frames_and_true_gaps(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        a,b=s["p1"],s["p2"]
        a.update(move=5,sa=0)
        b.update(id=13,move=606,x=.86,move_frame=0,margin=34)
        self.assertEqual(book.context(s)[0],"startup_check")
        self.assertEqual(options(s,"startup_check"),{"quick_punish":1})
        self.assertEqual(AssistRoute("quick_punish",s,"startup_check").step(s),("down","light"))
        b.update(x=1.2)
        self.assertEqual(AssistRoute("intercept",s,"startup_check").step(s),("down","medium"))
        b.update(x=.86,move_frame=7)
        self.assertNotIn("quick_punish",options(s,"react"))
        b.update(move_frame=25,margin=33)
        a.update(blocked_move=606,blockstun=4)
        s["recent_block"]=True
        self.assertEqual(punish_action(s,True),"quick_punish")
        self.assertEqual(AssistRoute("quick_punish",s,"punish").step(s),("down","light"))
        b["move"]=a["blocked_move"]=634
        self.assertIsNone(punish_action(s,True))
        a["blockstun"]=0
        b.update(move=609,move_frame=0)
        self.assertNotIn("quick_punish",options(s,"react"))

    def test_stocked_confirm_links_and_delayed_od_super(self):
        for sign in (1,-1):
            s=sample()
            a,b=s["p1"],s["p2"]
            a.update(move=9,sa=1.2,drive=1,flames=3)
            b.update(move=9,x=sign*1.24)
            back="left" if sign==1 else "right"
            route=AssistRoute("intercept",s,prefer_drive=False)
            route.step(s)
            hit=finish(s,600,0)
            hit["p1"].update(move=623,combo=1)
            self.assertEqual(route.step(hit),("down",))
            hit["frame"]+=2
            self.assertEqual(route.step(hit),("down",back))
            hit["frame"]+=2
            self.assertEqual(route.step(hit),(back,"medium"))
            hit["p1"].update(move=1032,move_frame=27,margin=45,combo=3,flames=2)
            self.assertEqual(route.step(hit),())
            hit["p1"]["move_frame"]=41
            self.assertEqual(route.step(hit),("heavy","special"))
            a.update(drive=3.6,sa=2)
            route=AssistRoute("intercept",s,prefer_drive=False)
            route.step(s)
            hit=finish(s,600,0)
            hit["p1"].update(move=623,combo=1)
            self.assertEqual(route.step(hit),(back,"assist","special"))
            hit["p1"].update(move=1034,combo=2,move_frame=16,margin=62)
            self.assertEqual(route.step(hit),())
            hit["p1"].update(combo=4,move_frame=42)
            self.assertEqual(route.step(hit),(back,"heavy","special"))

    def test_take_turn_differs_from_guaranteed_punish(self):
        book=Notebook(":memory:")
        self.addCleanup(book.db.close)
        s=sample()
        s["recent_block"]=True
        s["p1"].update(move=175,blocked_move=609,blockstun=1)
        s["p2"].update(id=13,move=609,move_frame=14,margin=18,x=.89)
        self.assertIsNone(punish_action(s,True))
        self.assertEqual(book.context(s)[0],"take_turn")
        self.assertEqual(AssistRoute("quick_punish",s,"take_turn").step(s),("down","light"))
        s["p2"]["x"]=1.25
        self.assertNotEqual(book.context(s)[0],"take_turn")

    def test_drive_flame_heavy_then_sa2_on_juggle(self):
        s=sample()
        s["p1"].update(move=9,flames=2,drive=4.6,sa=2.1)
        s["p2"].update(move=9,x=1.25)
        route=AssistRoute("intercept",s)
        route.step(s)
        for move,combo,mf,margin,expected in (
                (623,1,7,27,("parry",)),(761,1,2,35,()),(761,1,9,35,("left","heavy")),
                (643,2,20,24,("assist","medium")),(616,3,7,25,("down",)),
                (616,3,7,25,("down","left")),(616,3,7,25,("left","heavy")),
                (1033,4,12,55,()),(1033,5,52,55,("left","heavy","special"))):
            # Stay on the same hit during hitstop while input frames advance.
            s=finish(s,300 if combo>s["p1"]["combo"] else 0,0)
            if move==761:
                s["p1"]["drive"]=1.6
            if move==643:
                s["p2"]["x"]=1.1
            s["p1"].update(move=move,combo=combo,move_frame=mf,margin=margin)
            if move==761 and mf==9:
                s["frame"]-=4
            self.assertEqual(route.step(s),expected)
        self.assertTrue(route.rush_started)

    def test_medium_punish_links_heavy_only_with_nine_frames_advantage(self):
        start = sample()
        start["p1"]["move"] = 9
        for advantage in (8,9):
            route = AssistRoute("medium",start,"punish")
            route.step(start)
            hit = finish(start,600,0)
            hit["p1"].update(move=616,combo=1,move_frame=6,margin=24)
            hit["p2"]["hitstun"] = 18+advantage
            if advantage == 8:
                self.assertEqual(route.step(hit),("parry",))
                continue
            self.assertEqual(route.step(hit),())
            hit["p1"]["move_frame"] = 21
            hit["frame"] += 16
            self.assertEqual(route.step(hit),("assist","heavy"))
            hit["p1"].update(move=605,combo=1)
            self.assertEqual(route.step(hit),())
            hit["p1"]["combo"] = 2
            hit["frame"] += 9
            self.assertEqual(route.step(hit),("parry",))

    def test_drive_cancel_miss_and_damage_selection(self):
        start = sample()
        start["p1"].update(move=9,sa=0)
        start["p2"].update(move=9,x=1.1)
        hit = finish(start,500,0)
        hit["p1"].update(move=623,combo=1)
        with tempfile.TemporaryDirectory() as d:
            book = Notebook(Path(d)/"routes.db")
            book.observe(start)
            for prefer in (True,True,False,False):
                self.assertEqual(book.prefer_extension(start,"intercept","react"),prefer)
                route = AssistRoute("intercept",start,"react",prefer)
                route.step(start)
                route.step(hit)
                end = finish(hit,0 if prefer else 600,0)
                end["p1"].update(move=623 if prefer else 1024,combo=1 if prefer else 2)
                controls = route.step(end)
                if prefer:
                    self.assertEqual(controls,("left",))
                book.record(book.round_id,start,end,"intercept","react",9,[[10,9,9,6,0]],route)
            with patch("mai_combat.random.random",return_value=0.5):
                self.assertFalse(book.prefer_extension(start,"intercept","react"))
                start["p1"]["sa"] = 3
                self.assertIsNone(book.prefer_extension(start,"intercept","react"))
            self.assertEqual(book.db.execute("SELECT SUM(rush_started) FROM conversion_routes").fetchone(),(0,))
            book.db.close()

    def test_super_recovery_requires_the_correct_character_and_final_hit(self):
        s = sample()
        a,b = s["p1"],s["p2"]
        a.update(move=9)
        for move in (1200,1254,1260):
            b.update(id=13,move=move,move_frame=10,margin=70)
            self.assertEqual(options(s,"punish"),{"guard":1})
            b["move_frame"] = 13
            self.assertEqual(punish_action(s,False),"heavy")
            b["x"] = 1.7
            self.assertEqual(options(s,"react"),{"walk":1})
            self.assertFalse(ground_threat(s,"react"))
            b["x"] = .7
        for move in (1223,1224,1225):
            b.update(move=move,move_frame=75,margin=153)
            a["blocked_move"] = move
            s["recent_block"] = True
            self.assertEqual(options(s,"punish"),{"guard":1})
            b["move_frame"] = 136
            self.assertIsNone(punish_action(s,False))
            self.assertEqual(options(s,"punish"),{"heavy":1})
            b["x"] = 3
            self.assertEqual(options(s,"punish"),{"guard":1})
            b["x"] = .7
        b["id"] = 28
        self.assertIsNone(aki_super(s))


if __name__ == "__main__":
    unittest.main()
