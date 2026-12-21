import unittest
from datetime import datetime, timedelta, timezone
import pandas as pd
import paper_test

class PaperTestSafety(unittest.TestCase):
    def test_all_safety_flags_false(self):
        self.assertTrue(all(v is False for v in paper_test.SAFETY.values()))
    def test_state_window_is_30_days(self):
        now=datetime(2026,1,1,tzinfo=timezone.utc)
        state=paper_test.fresh_state(now)
        self.assertEqual(datetime.fromisoformat(state["ends_at_utc"])-now,timedelta(days=30))
        self.assertIsNone(state["open_trade"])
    def test_flat_market_does_not_signal(self):
        times=[datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(minutes=5*i) for i in range(60)]
        frame=pd.DataFrame({"timestamp":times,"end_time":[t+timedelta(minutes=5) for t in times],
            "open":[2000.0]*60,"high":[2001.0]*60,"low":[1999.0]*60,"close":[2000.0]*60})
        self.assertEqual(paper_test.signal_at(frame)[0],"WAIT")

if __name__=="__main__": unittest.main()
