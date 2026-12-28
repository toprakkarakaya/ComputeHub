"""The rules of the queue, without Docker: python3 -m unittest tests.test_rules"""
import unittest
from types import SimpleNamespace as N

from compute_hub import rules
from compute_hub.rules import GB


def link(name, cpus=4, memory=4, limit_cpus=None, limit_memory=None, cards=0, vram=0, gpu_why=None, disk=50, **more):
    room = {"cpus": cpus, "memory": memory * GB, "disk": disk * GB, "cards": cards, "vram": vram * GB, "gpu_why": gpu_why}
    l = N(name=name, state="online", takes=True, why=None, free=room, empty=dict(room),
          limits={"cpus": limit_cpus or cpus, "memory": (limit_memory or memory) * GB, "cards": cards, "vram": 8 * GB})
    l.__dict__.update(more)
    return l


def job(name="j", cpus=1, memory=1, gpu=False, vram=0, on=None):
    return N(name=name, cpus=cpus, memory=memory * GB, gpu=gpu, vram=vram * GB, on=on, passed=None)


def run(*jobs, ready=()):
    return N(waiting=list(jobs), ready={name: "ready" for name in ready})


def names(starts):
    return [(j.name, l.name) for j, l in starts]


class Rules(unittest.TestCase):
    def test_goes_to_the_largest_free_share(self):
        pc, laptop = link("pc", 8, 4), link("laptop", 12, 12, 14, 12)
        starts, _ = rules.plan([run(job(memory=2), ready=("pc", "laptop"))], [pc, laptop], 0)
        self.assertEqual(names(starts), [("j", "laptop")])

    def test_a_batch_spreads_and_never_overfills(self):
        pc, laptop = link("pc", 2, 4), link("laptop", 3, 8)
        r = run(*[job(str(i)) for i in range(9)], ready=("pc", "laptop"))
        starts, _ = rules.plan([r], [pc, laptop], 0)
        used = [l for _, l in names(starts)]
        self.assertEqual((used.count("pc"), used.count("laptop"), len(r.waiting)), (2, 3, 4))
        self.assertEqual([j.name for j, _ in starts], ["0", "1", "2", "3", "4"])
        self.assertEqual((pc.free["cpus"], laptop.free["memory"]), (0, 5 * GB))

    def test_runs_take_turns(self):
        big, short = run(*[job(f"b{i}") for i in range(9)], ready=("pc",)), run(job("s"), ready=("pc",))
        runs, pc = [big, short], link("pc", 2, 8)
        starts, _ = rules.plan(runs, [pc], 0)
        self.assertEqual([j.name for j, _ in starts], ["b0", "s"])

    def test_the_turn_is_remembered(self):
        a, b = run(*[job(f"a{i}") for i in range(5)], ready=("pc",)), run(*[job(f"b{i}") for i in range(5)], ready=("pc",))
        runs, order = [a, b], []
        for _ in range(4):
            starts, _ = rules.plan(runs, [link("pc", 1)], 0)
            order += [j.name for j, _ in starts]
        self.assertEqual(order, ["a0", "b0", "a1", "b1"])

    def test_small_overtakes_large_until_five_minutes(self):
        large, r = job("large", cpus=4), None
        r = run(large, *[job(f"s{i}") for i in range(9)], ready=("pc",))
        pc = link("pc", 1, 8, limit_cpus=4)
        pc.empty["cpus"] = 4
        self.assertEqual(names(rules.plan([r], [pc], 1000)[0]), [("s0", "pc")])
        self.assertEqual(large.passed, 1000)
        pc.free["cpus"] = 1
        self.assertEqual(names(rules.plan([r], [pc], 1299)[0]), [("s1", "pc")])
        pc.free["cpus"] = 3
        self.assertEqual(rules.plan([r], [pc], 1301)[0], [])
        pc.free["cpus"] = 4
        self.assertEqual(names(rules.plan([r], [pc], 1302)[0]), [("large", "pc")])

    def test_no_computer_is_kept_free_if_it_could_not_take_the_large_one_anyway(self):
        large = job("large", cpus=4)
        large.passed = 0
        pc = link("pc", 1, 8, limit_cpus=4)
        pc.empty["cpus"] = 2  # other programs use the rest
        self.assertEqual(names(rules.plan([run(large, job("s"), ready=("pc",))], [pc], 9999)[0]), [("s", "pc")])

    def test_only_the_computers_that_are_needed_are_prepared(self):
        pc, laptop = link("pc", 2), link("laptop", 4)
        starts, prepare = rules.plan([run(job())], [pc, laptop], 0)
        self.assertEqual((starts, [l.name for _, l in prepare]), ([], ["laptop"]))
        starts, prepare = rules.plan([run(*[job(str(i)) for i in range(6)])], [pc, laptop], 0)
        self.assertEqual(sorted(l.name for _, l in prepare), ["laptop", "pc"])
        self.assertEqual(laptop.free["cpus"], 4)  # nothing started, nothing taken

    def test_a_slow_computer_does_not_hold_up_a_ready_one(self):
        r = run(job(), ready=("pc",))
        r.ready["laptop"] = "preparing"
        starts, prepare = rules.plan([r], [link("pc", 2), link("laptop", 14)], 0)
        self.assertEqual((names(starts), prepare), ([("j", "pc")], []))

    def test_who_takes_no_jobs(self):
        for change, why in (({"state": "off"}, "off"), ({"state": "locked"}, "password needed"), ({"takes": False}, "switched off"),
                            ({"state": "changed"}, "certificate changed")):
            l = link("laptop", **change)
            r = run(job(), ready=("laptop",))
            self.assertEqual(rules.plan([r], [l], 0), ([], []))
            self.assertIn(why, rules.waiting_for(r, r.waiting[0], [l]))
            self.assertIsNone(rules.never(r, r.waiting[0], [l]))

    def test_gpu(self):
        r = run(job(gpu=True, vram=3), ready=("a", "b", "c", "d"))
        busy = link("a", cards=1, vram=4, gpu_why="the RPC server is using the card")
        full, none = link("b", cards=1, vram=2), link("c")
        self.assertEqual(rules.plan([r], [busy, full, none], 0)[0], [])
        text = rules.waiting_for(r, r.waiting[0], [busy, full, none])
        for part in ("a: the RPC server is using the card", "b: 2.0 GB of VRAM free, 3.0 GB needed", "c: no graphics card for jobs"):
            self.assertIn(part, text)
        self.assertEqual(names(rules.plan([r], [none, link("d", cards=1, vram=4)], 0)[0]), [("j", "d")])
        r = run(job("1", gpu=True), job("2", gpu=True), ready=("d",))
        self.assertEqual(names(rules.plan([r], [link("d", cards=1, vram=4)], 0)[0]), [("1", "d")])

    def test_never(self):
        pc, laptop = link("pc", 8, 4), link("laptop", 14, 12)
        r = run()
        self.assertIsNone(rules.never(r, job(cpus=9), [pc, laptop]))
        self.assertIn("laptop: has 14 threads for jobs", rules.never(r, job(cpus=15), [pc, laptop]))
        self.assertIn("pc: has 4.0 GB for jobs", rules.never(r, job(memory=6, on="pc"), [pc, laptop]))
        self.assertIn("no computer called", rules.never(r, job(on="x"), [pc, laptop]))
        self.assertIn("no graphics card", rules.never(r, job(gpu=True), [pc, laptop]))
        self.assertIn("its graphics card has 8.0 GB", rules.never(r, job(gpu=True, vram=9), [link("a", cards=1)]))
        self.assertIn("no computer has been added", rules.never(r, job(), []))
        unknown = link("new", state="locked", limits=None, free=None, empty=None)
        self.assertIsNone(rules.never(r, job(cpus=99), [pc, unknown]))
        r.ready["pc"] = r.ready["laptop"] = "failed: no such image"
        self.assertIn("no such image", rules.never(r, job(), [pc, laptop]))

    def test_disk(self):
        l = link("pc", disk=4)
        r = run(job(), ready=("pc",))
        self.assertEqual(rules.plan([r], [l], 0)[0], [])
        self.assertIn("4.0 GB of disk free", rules.waiting_for(r, r.waiting[0], [l]))

    def test_memory_is_counted_strictly(self):
        # 10 GB free, two jobs of 2 GB: one uses 0.5 GB of its 2, one all of it. 1.5 GB are still promised, 3 stay free.
        room = rules.room(threads=20, busy=0.5, limit_cpus=8, available=10 * GB, limit_memory=12 * GB, keep=3 * GB,
                          jobs=[(1, 2 * GB, GB // 2), (2, 2 * GB, 2 * GB)])
        self.assertEqual((room["cpus"], room["memory"]), (5, 5.5 * GB))
        self.assertEqual(rules.room(20, 0.9, 8, 10 * GB, 4 * GB, 3 * GB, []), {"cpus": 2.0, "memory": 4 * GB})
        self.assertEqual(rules.room(20, None, 8, None, 4 * GB, 3 * GB, []), {"cpus": 8, "memory": 0})  # unknown memory: no job

    def test_caps_from_the_page(self):
        limits = {"cpus": 14, "memory": 12 * GB, "cards": 1, "vram": 8 * GB}
        free = {"cpus": 10, "memory": 9 * GB, "disk": 50 * GB, "cards": 1, "vram": 6 * GB, "gpu_why": None}
        empty = dict(free, cpus=14, memory=12 * GB, vram=8 * GB)
        self.assertEqual(rules.capped(limits, free, empty, {}), (limits, free, empty))
        l, f, e = rules.capped(limits, free, empty, {"cpus": 6, "memory": 4 * GB, "vram": 3 * GB}, used=(4, 3 * GB))
        self.assertEqual((l["cpus"], l["memory"], l["vram"], l["cards"]), (6, 4 * GB, 3 * GB, 1))
        self.assertEqual((f["cpus"], f["memory"], f["vram"], f["disk"]), (2, GB, 3 * GB, 50 * GB))
        self.assertEqual((e["cpus"], e["memory"]), (6, 4 * GB))
        self.assertEqual(limits["cpus"], 14)  # the computer's own values stay
        l, f, _ = rules.capped(limits, free, empty, {"cpus": 99, "memory": GB}, used=(0, 2 * GB))  # above its own, or lowered under running jobs
        self.assertEqual((l["cpus"], f["cpus"], f["memory"]), (14, 10, 0))
        l, f, e = rules.capped(limits, free, empty, {"vram": 0})
        self.assertEqual((l["cards"], f["cards"], e["cards"]), (0, 0, 0))
        self.assertIn("no graphics card", rules.never(run(), job(gpu=True), [link("a", cards=1, limits=l)]))

    def test_sizes(self):
        self.assertEqual([rules.parse_size(x) for x in ("4g", "512M", "1.5GB", 1000, "2 GiB")], [4 * GB, GB // 2, GB * 3 // 2, 1000, 2 * GB])
        self.assertEqual([rules.parse_time(x) for x in ("30m", "20", "1.5h", 90)], [1800, 20, 5400, 90])
        for bad in ("", "g", "-1g", "nan", "1x"):
            with self.assertRaises(ValueError):
                rules.parse_size(bad)


if __name__ == "__main__":
    unittest.main()
