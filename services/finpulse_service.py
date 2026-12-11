import io
import csv

def calculate_finpulse_projection(mode="SIP", amount=10000.0, expected_return=12.0, years=10, inflation=6.0, tax_rule="LTCG_12_5"):
    """
    FinPulse Phase 6 Calculator Engine:
    - Computes Conservative (-3%), Base, and Optimistic (+3%) scenarios.
    - Returns Year-by-Year Breakdown with Total Invested, Est. Gains, Nominal Value, and Inflation-Adjusted Real Value.
    - Applies optional FY 26-27 Indian capital gains tax estimate.
    """
    amt = max(100.0, float(amount or 10000.0))
    base_r = max(1.0, float(expected_return or 12.0))
    yrs = max(1, min(40, int(years or 10)))
    inf = max(0.0, float(inflation or 6.0)) / 100.0
    is_sip = (mode or "SIP").upper() == "SIP"

    def _run_scenario(ann_pct):
        r_ann = ann_pct / 100.0
        r_m = r_ann / 12.0
        rows = []
        invested = 0.0
        val = 0.0 if is_sip else amt
        if not is_sip:
            invested = amt
        for y in range(1, yrs + 1):
            if is_sip:
                for _ in range(12):
                    val = (val + amt) * (1.0 + r_m)
                    invested += amt
            else:
                val = val * (1.0 + r_ann)
            real_val = val / ((1.0 + inf) ** y)
            gains = val - invested
            rows.append({
                "year": y,
                "invested": round(invested, 2),
                "gains": round(gains, 2),
                "nominal": round(val, 2),
                "real": round(real_val, 2),
            })
        final_nom = rows[-1]["nominal"]
        final_gains = rows[-1]["gains"]
        tax = 0.0
        if tax_rule == "LTCG_12_5" and final_gains > 125000:
            tax = (final_gains - 125000.0) * 0.125
        elif tax_rule == "STCG_20" and final_gains > 0:
            tax = final_gains * 0.20
        return {
            "rate_pct": round(ann_pct, 1),
            "final_nominal": round(final_nom, 2),
            "final_after_tax": round(final_nom - tax, 2),
            "est_tax": round(tax, 2),
            "rows": rows,
        }

    cons = _run_scenario(max(1.0, base_r - 3.0))
    base = _run_scenario(base_r)
    opt = _run_scenario(base_r + 3.0)

    return {
        "ok": True,
        "mode": "SIP" if is_sip else "LUMPSUM",
        "scenarios": {
            "conservative": {"rate": cons["rate_pct"], "value": cons["final_nominal"]},
            "base": {"rate": base["rate_pct"], "value": base["final_nominal"], "after_tax": base["final_after_tax"], "est_tax": base["est_tax"]},
            "optimistic": {"rate": opt["rate_pct"], "value": opt["final_nominal"]},
        },
        "yearly": base["rows"],
    }

SAMPLE_MOM_DISCLOSURES = {
    "fund_name": "Parag Parikh Flexi Cap Fund (Sample MoM Disclosure)",
    "prev_month": "Oct 2026",
    "curr_month": "Nov 2026",
    "holdings": [
        {"stock": "HDFC Bank Ltd", "prev_pct": 7.85, "curr_pct": 8.10, "change_pct": 0.25, "status": "INCREASED"},
        {"stock": "Bajaj Holdings & Inv", "prev_pct": 6.90, "curr_pct": 6.90, "change_pct": 0.00, "status": "UNCHANGED"},
        {"stock": "Coal India Ltd", "prev_pct": 5.95, "curr_pct": 5.80, "change_pct": -0.15, "status": "DECREASED"},
        {"stock": "ITC Ltd", "prev_pct": 4.60, "curr_pct": 4.90, "change_pct": 0.30, "status": "INCREASED"},
        {"stock": "Alphabet Inc (US)", "prev_pct": 5.00, "curr_pct": 5.10, "change_pct": 0.10, "status": "INCREASED"},
        {"stock": "Power Grid Corp", "prev_pct": 0.00, "curr_pct": 1.45, "change_pct": 1.45, "status": "NEW ENTRY"},
        {"stock": "Hero MotoCorp", "prev_pct": 0.85, "curr_pct": 0.00, "change_pct": -0.85, "status": "EXITED"},
    ],
}

def compare_mom_csv_text(prev_csv, curr_csv):
    """Compare two simple CSV disclosures (columns: stock, pct) and tag NEW ENTRY / EXITED / INCREASED / DECREASED."""
    def _parse(txt):
        out = {}
        reader = csv.reader(io.StringIO(txt.strip()))
        for row in reader:
            if len(row) < 2:
                continue
            name = row[0].strip()
            try:
                val = float(row[1].strip().replace("%", ""))
            except ValueError:
                continue
            if name:
                out[name] = val
        return out

    p_map = _parse(prev_csv)
    c_map = _parse(curr_csv)
    all_stocks = sorted(set(p_map.keys()) | set(c_map.keys()))
    rows = []
    for s in all_stocks:
        pv = p_map.get(s, 0.0)
        cv = c_map.get(s, 0.0)
        diff = round(cv - pv, 2)
        if pv == 0 and cv > 0:
            st = "NEW ENTRY"
        elif cv == 0 and pv > 0:
            st = "EXITED"
        elif diff > 0:
            st = "INCREASED"
        elif diff < 0:
            st = "DECREASED"
        else:
            st = "UNCHANGED"
        rows.append({"stock": s, "prev_pct": pv, "curr_pct": cv, "change_pct": diff, "status": st})
    rows.sort(key=lambda x: abs(x["change_pct"]), reverse=True)
    return {"ok": True, "holdings": rows}
