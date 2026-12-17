"""Cross-check cached XQRS timings against a necessary-condition bound on long backsearches."""
import argparse
from pathlib import Path

import numpy as np
import wfdb
from wfdb.processing import XQRS
from ecgscroll.precache_peaks import cache_path, detect_record


def verify_record(record):
    if wfdb.__version__ != "4.3.1":
        raise RuntimeError("This predicate was checked for wfdb 4.3.1.")
    original = XQRS._backsearch
    cached = np.load(Path(cache_path(record, "ltafdb")))
    skipped = 0

    def checked(self):
        nonlocal skipped
        i, j = self.last_qrs_peak_num, self.peak_num
        if i is None or j-i <= 256:
            return original(self)
        start = i+1
        while start <= j and self.peak_inds_i[start]-self.last_qrs_ind < max(
                self.t_inspect_period, self.ref_period+1):
            if self._is_qrs(peak_num=start, backsearch=True):
                return original(self)
            start += 1
        if not hasattr(self, "_audit_values"):
            self._audit_values = self.sig_i[self.peak_inds_i]
        v = self._audit_values[start:j+1]
        # wfdb's backsearch can change state only after a strict threshold crossing.
        if len(v) == 0 or np.max(v) <= self.qrs_thr/2:
            skipped += len(v)
            return
        return original(self)

    XQRS._backsearch = checked
    try:
        peaks, _ = detect_record(record, "ltafdb")
    finally:
        XQRS._backsearch = original
    np.testing.assert_array_equal(peaks, cached)
    print(record, len(peaks), "equal, skipped candidates", skipped, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("records", nargs="*", default=["117", "06"])
    for rec in parser.parse_args().records:
        verify_record(rec)
