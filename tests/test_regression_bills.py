"""All 31 test bills dropped into ABC's intake (XYZ's bills deliberately misplaced).

Expected per bill: owning client, category and total (tests/fixtures/expected.csv).
Run in rules-only mode (no Laya) - the hardest setting. The rule that matters most:
a bill may go to review, but it must NEVER be auto-filed under the wrong client or type.
"""
import csv
import shutil
import threading

from conftest import FIXTURES


def test_all_bills(firm, ocr):
    from casorter import engine as cs

    expected = {r["file"]: r for r in csv.DictReader(open(FIXTURES / "expected.csv", encoding="utf-8"))}
    intake = cs.INTAKE_DIR / "CL003_ABC_Enterprises_Pvt_Ltd"
    for f in expected:
        shutil.copy(FIXTURES / "bills" / f, intake / f)

    sorter = cs.Sorter(classifier=cs.HybridClassifier(None), ocr=ocr)
    # submit all at once, like "Re-sort all" - results must not get mixed between bills
    threads = [threading.Thread(target=sorter.process, args=(intake / f,)) for f in expected]
    [t.start() for t in threads]
    [t.join() for t in threads]

    rows = {r["filename"]: r for r in csv.DictReader(open(cs.REGISTER_CSV, encoding="utf-8"))}
    wrong, review, details = [], [], []
    for f, exp in expected.items():
        r = rows.get(f)
        assert r, f"{f} was not processed"
        if r["category"].startswith("Needs_Review"):
            review.append(f)
            if exp["category"] != "Needs_Review":
                details.append(f"REVIEW {f}: {r['validation']}")
            continue
        if r["client"] != exp["client"] or r["category"] != exp["category"]:
            wrong.append(f"{f}: got {r['client']} / {r['category']}, expected {exp['client']} / {exp['category']}")
        elif exp["total"] and r["total_amount"] != exp["total"]:
            wrong.append(f"{f}: total {r['total_amount']} expected {exp['total']}")
    print("\n".join(details))
    assert not wrong, "Wrongly auto-filed:\n" + "\n".join(wrong)
    assert len(review) <= 2, f"Too many sent to review ({len(review)}): {review}"
