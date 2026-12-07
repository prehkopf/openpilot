# Drive report part 2: steer faults, brake disengages in context, gas overrides, accel tracking by request band, lateral error by speed.
# usage: tracking.py <extract.json>
# Every stream is resampled onto carState time (card and controlsd publish with different lengths and start times).
import collections
import json
import sys

import numpy as np

MPH = 2.23694
LAG_S = 0.5
MAX_GAP_S = 0.05


def runs(mask):
  m = np.concatenate([[0], mask.astype(int), [0]])
  d = np.diff(m)
  s = np.flatnonzero(d == 1)
  e = np.flatnonzero(d == -1)
  return list(zip(s, e, strict=True))


def resample(ts, vals, T, max_gap=MAX_GAP_S):
  """Nearest sample of (ts, vals) for each T[i]. ok is False where the nearest sample is further than max_gap away."""
  ts = np.asarray(ts, dtype=float)
  vals = np.asarray(vals)
  T = np.asarray(T, dtype=float)
  if len(ts) == 0:
    return np.zeros(len(T), dtype=vals.dtype), np.zeros(len(T), dtype=bool)
  if len(ts) == 1:
    idx = np.zeros(len(T), dtype=int)
  else:
    idx = np.clip(np.searchsorted(ts, T), 1, len(ts) - 1)
    idx = np.where(T - ts[idx - 1] <= ts[idx] - T, idx - 1, idx)
  ok = np.abs(ts[idx] - T) <= max_gap
  return vals[idx], ok


def load_streams(D):
  cs = D['cs']
  T = np.array([r[0] for r in cs])
  S = {'T': T}
  S['v'] = np.array([r[1] for r in cs])
  S['a'] = np.array([r[2] for r in cs])
  S['gasP'] = np.array([r[3] for r in cs])
  S['brkP'] = np.array([r[4] for r in cs])
  S['strP'] = np.array([r[5] for r in cs])
  S['stf'] = np.array([r[12] for r in cs])
  S['vc'] = np.array([r[8] for r in cs])
  S['cren'] = np.array([r[9] for r in cs])
  S['dt'] = float(np.median(np.diff(T)))
  cc = D['cc']
  Tc = [r[0] for r in cc]
  ok_cc = None
  for key, col in (('en', 1), ('lat', 2), ('lon', 3), ('acmd', 4), ('tcmd', 5), ('pitch', 7)):
    S[key], ok_cc = resample(Tc, np.array([r[col] for r in cc]), T)
  co = D['co']
  S['tcan'], ok_co = resample([r[0] for r in co], np.array([r[3] for r in co]), T)
  ctl = D['ctl']
  Tt = [r[0] for r in ctl]
  for key, col in (('sat', 1), ('act', 2), ('des', 3)):
    S[key], ok_ctl = resample(Tt, np.array([r[col] for r in ctl]), T)
  S['en'] = S['en'].astype(bool) & ok_cc
  S['lat'] = S['lat'].astype(bool) & ok_cc
  S['lon'] = S['lon'].astype(bool) & ok_cc
  S['sat'] = S['sat'].astype(bool) & ok_ctl
  S['ok_cc'] = ok_cc
  S['ok_co'] = ok_co
  S['ok_ctl'] = ok_ctl
  return S


def long_tracking(S, lag_s=LAG_S):
  T, v, a, acmd, dt = S['T'], S['v'], S['a'], S['acmd'], S['dt']
  m = S['lon'] & ~S['gasP'] & (v > 0.5) & S['ok_cc']
  j = np.searchsorted(T, T + lag_s - dt / 2)
  jc = np.minimum(j, len(T) - 1)
  okj = (j < len(T)) & (np.abs(T[jc] - (T + lag_s)) <= MAX_GAP_S)
  sel = m & okj
  err = a[jc][sel] - acmd[sel]
  bands = []
  for lo, hi in ((-9, -1), (-1, -0.3), (-0.3, 0.3), (0.3, 1), (1, 9)):
    mm = (acmd >= lo) & (acmd < hi) & sel
    if mm.sum() * dt > 0.5:
      bands.append((lo, hi, mm.sum() * dt, float((a[jc][mm] - acmd[mm]).mean())))
  mean = float(err.mean()) if len(err) else float('nan')
  rms = float(np.sqrt((err ** 2).mean())) if len(err) else float('nan')
  return {"mask": m, "engaged_s": m.sum() * dt, "mean": mean, "rms": rms, "bands": bands}


def lateral_bands(S):
  v, dt, des, act, tcmd, tcan, sat = S['v'], S['dt'], S['des'], S['act'], S['tcmd'], S['tcan'], S['sat']
  ml = S['lat'] & ~S['strP'] & (v > 1) & S['ok_ctl'] & S['ok_co']
  out = []
  for lo, hi in ((0, 15), (15, 25), (25, 35), (35, 45), (45, 60)):
    mm = ml & (v * MPH >= lo) & (v * MPH < hi)
    if mm.sum() * dt < 1.0:
      continue
    e = act[mm] - des[mm]
    out.append({
      'lo': lo, 'hi': hi, 'n_s': mm.sum() * dt,
      'des_p95': np.percentile(abs(des[mm]), 95),
      'err_rms': np.sqrt((e ** 2).mean()),
      'cmd_p99': np.percentile(abs(tcmd[mm]), 99),
      'cmd_max': abs(tcmd[mm]).max(),
      'can_max': abs(tcan[mm]).max(),
      'at2550': (abs(tcan[mm]) >= 2550).mean() * 100,
      'over2560': (abs(tcan[mm]) > 2560).mean() * 100,
      'sat_pct': sat[mm].mean() * 100,
    })
  return out


def report(D):
  S = load_streams(D)
  T, v, a, gasP, brkP, strP = S['T'], S['v'], S['a'], S['gasP'], S['brkP'], S['strP']
  stf, vc, cren, en, lat = S['stf'], S['vc'], S['cren'], S['en'], S['lat']
  acmd, tcmd, pitch, tcan, sat, act, des = S['acmd'], S['tcmd'], S['pitch'], S['tcan'], S['sat'], S['act'], S['des']
  n = len(T)
  print("== steerFaultTemporary runs ==")
  for s, e in runs(stf):
    print(f"  {T[s]/60:5.2f}m for {T[e-1]-T[s]:4.1f}s speed {v[s]*MPH:4.1f}->{v[e-1]*MPH:4.1f} mph engaged={en[s:e].any()} latActive={lat[s:e].any()}")
  print("== cruiseState.enabled while OP disengaged runs (cruiseMismatch src) ==")
  for s, e in runs(cren & ~en):
    if T[e-1] - T[s] > 1:
      print(f"  {T[s]/60:5.2f}m for {T[e-1]-T[s]:4.1f}s")
  print("== context before brake disengages (last 6s) ==")
  rad = D['rad']
  Tr = np.array([r[0] for r in rad])
  lp = D['lp']
  Tl = np.array([r[0] for r in lp])
  for _s, e in runs(en):
    j = e  # first disengaged idx
    if j < n and brkP[max(0, j-30):j+3].any():
      print(f" disengage at {T[j]/60:.2f}m, {v[j]*MPH:.1f} mph")
      for off in (-6, -4, -3, -2, -1, -0.5, 0):
        i = np.searchsorted(T, T[j] + off)
        k = min(np.searchsorted(Tr, T[i]), len(rad) - 1)
        li = min(np.searchsorted(Tl, T[i]), len(lp) - 1)
        r = rad[k]
        p = lp[li]
        lead = f"lead {r[2]:5.1f}m rel {r[3]*MPH:+5.1f}mph" if r[1] else "no lead"
        print(f"   {off:+5.1f}s v {v[i]*MPH:5.1f} set {vc[i]*0.621371:5.1f}  aEgo {a[i]:+.2f} cmd {acmd[i]:+.2f}  {lead}  src {p[1]} stop={p[3]}")
  print("== gas override runs > 1s (while engaged) ==")
  for s, e in runs(gasP & en):
    if T[e-1] - T[s] > 1:
      i = max(0, s - 50)
      head = f"  {T[s]/60:5.2f}m for {T[e-1]-T[s]:4.1f}s v {v[i]*MPH:4.1f} set {vc[i]*0.621371:4.1f}"
      print(head + f" cmd(before) {acmd[i]:+.2f} aEgo {a[i]:+.2f} pitch {np.degrees(pitch[i]):+.1f}deg")
  # long tracking when longActive and not gas
  lt = long_tracking(S)
  m = lt["mask"]
  print(f"\n== long: engaged-long {lt['engaged_s']:.0f}s; accel tracking err (aEgo@+0.5s - cmd): mean {lt['mean']:+.2f} rms {lt['rms']:.2f}")
  for lo, hi, n_s, mean in lt["bands"]:
    print(f"   cmd {lo:+}..{hi:+}: n={n_s:5.0f}s mean err {mean:+.2f}")
  if m.any():
    print(f"   min cmd {acmd[m].min():+.2f}, min aEgo engaged {a[m].min():+.2f}, max aEgo {a[m].max():+.2f}")
  jerk = np.diff(a) / np.diff(T)
  jj = jerk[m[1:]]
  if len(jj):
    print(f"   |jerk|>3 m/s3 frac {(np.abs(jj)>3).mean()*100:.1f}%  >5: {(np.abs(jj)>5).mean()*100:.2f}%")
  # stops
  print("== standstill episodes while engaged ==")
  for s, e in runs((v < 0.3) & en):
    print(f"  {T[s]/60:5.2f}m held {T[e-1]-T[s]:.1f}s")
  # pitch / grade
  if en.any():
    print(f"pitch range engaged {np.degrees(pitch[en]).min():+.1f}..{np.degrees(pitch[en]).max():+.1f} deg")
  # lateral
  print("\n== lateral (latActive, no steer override) ==")
  for b in lateral_bands(S):
    head = f"  {b['lo']:2d}-{b['hi']:2d} mph: {b['n_s']:5.0f}s"
    parts = [
      f"|desLatAcc| p95 {b['des_p95']:.2f}",
      f"err rms {b['err_rms']:.3f}",
      f"|cmd| p99 {b['cmd_p99']:.2f} max {b['cmd_max']:.2f}",
      f"|can| max {b['can_max']:.0f}",
      f"at>=2550 {b['at2550']:.1f}%",
      f">2560 {b['over2560']:.2f}%",
      f"saturated {b['sat_pct']:.2f}%",
    ]
    print(head + "  " + "  ".join(parts))
  print("== steer override runs while engaged > 0.5s ==")
  for s, e in runs(strP & en):
    if T[e-1] - T[s] > 0.5:
      i = max(0, s - 20)
      print(f"  {T[s]/60:5.2f}m for {T[e-1]-T[s]:4.1f}s v {v[i]*MPH:4.1f}  desLat {des[i]:+.2f} actLat {act[i]:+.2f} cmd {tcmd[i]:+.2f} can {tcan[i]:+.0f}")
  print("== saturated runs ==")
  for s, e in runs(sat & lat):
    if T[e-1] - T[s] > 0.3:
      print(f"  {T[s]/60:5.2f}m for {T[e-1]-T[s]:4.1f}s v {v[s]*MPH:4.1f} desLat {des[s]:+.2f} actLat {act[s]:+.2f} can {tcan[s]:+.0f}")
  tq = D['tq']
  print("\ntorque learner last:", tq[-1] if tq else None)
  ps = D['ps']
  print("panda: rxInvalid max", max(p[2] for p in ps), "txBlocked max", max(p[3] for p in ps),
        "faults", collections.Counter(p[4] for p in ps), "safety", collections.Counter((p[5], p[6]) for p in ps))


def main(argv=None):
  argv = sys.argv if argv is None else argv
  with open(argv[1]) as f:
    report(json.load(f))


if __name__ == "__main__":
  main(sys.argv)
