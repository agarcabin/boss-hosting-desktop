from test_recommend_region import Demo, CONFIG, TARGET
from adapters import recommend_region as rr
import hr_job
from platform_client import PlatformClient
import unittest

class Multi(Demo):
    def __init__(self):
        super().__init__()
        self.picked = []
        self.captured = []
        self.loss = False
        self.single = False

    def refresh(self):
        self.selected = "北仑区·" + str(len(self.picked)) if self.picked else "北仑区"

    def dispatch_action_once(self, n):
        if n.op == "area":
            self.actions.append(n.op)
            if n.CurrentName in self.picked:
                self.picked.remove(n.CurrentName)
            else:
                if self.single:
                    self.picked.clear()
                self.picked.append(n.CurrentName)
            self.refresh()
            return {"ok":True}
        if n.op == 'confirm':
            self.captured = list(self.picked)
            if self.loss:
                self.captured[-1] = "其他"
        r=super().dispatch_action_once(n)
        if n.op == 'trigger':
            self.picked = list(self.captured)
        if n.op in ('district','all'):
            self.picked=[]
        return r

class MultiTest(unittest.TestCase):
    region=dict(CONFIG, area="小港、大榭")

    def test_compile(self):
        f=PlatformClient._compile_hr_compatible_markdown
        src=f("", config_json={"list_filters":{"region":self.region}},title=TARGET)
        self.assertEqual(hr_job.parse(src)["list_filters"]["region"],self.region)
        for area in ('小港、', '小港、小港', '不限、小港'):
            with self.assertRaises(hr_job.ConfigError):
                hr_job.normalize_list_filters(dict(region=dict(CONFIG,area=area)))

    def test_set_and_verify(self):
        a=Multi()
        self.assertEqual(rr.apply(a,TARGET,self.region,lambda:None)[0],"北仑区·2")
        self.assertEqual(a.captured,["小港","大榭"])
        self.assertEqual(a.actions.count("confirm"),1)
        self.assertEqual(a.actions.count("area"),6)
        self.assertFalse(a.open)

    def test_unknown(self):
        a=Multi()
        with self.assertRaises(rr.RegionError):
            rr.apply(a,TARGET,dict(CONFIG,area='小港、未知'),lambda:None)
        self.assertNotIn('confirm',a.actions)
        self.assertNotIn('area',a.actions)

    def test_single_only(self):
        a=Multi()
        a.single=True
        with self.assertRaises(rr.RegionError):
            rr.apply(a,TARGET,self.region,lambda:None)
        self.assertNotIn('confirm',a.actions)

    def test_wrong_after_save(self):
        a=Multi()
        a.loss=True
        with self.assertRaises(rr.RegionError):
            rr.apply(a,TARGET,self.region,lambda:None)
