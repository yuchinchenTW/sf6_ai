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
    def test_honda_oicho_startup_and_confirmed_escape(self):
        from mai_combat import throw_defense_result,throw_response
        for side in (-1,1):
            for move in (983,998):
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

    def test_honda_waits_for_early_counter_before_committing(self):
        from mai_combat import opener_watch_frames
        for side in (-1,1):
            s=sample()
            s["p1"].update(x=side*7.64,move=5)
            s["p2"].update(id=20,x=side*6.23,move=9,move_frame=3)
            s["approaching"]=True
            self.assertEqual(opener_watch_frames(s,"heavy","approach_check"),3)
            self.assertEqual(opener_watch_frames(s,"heavy","punish"),0)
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
