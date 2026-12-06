# ruff: noqa
# Drive report part 1: engagements, disengage causes, events, errors.  usage: engagements.py <extract.json>
import json, sys, numpy as np, collections

FLAG_NAMES=['enable','noEntry','warning','userDisable','softDisable','immediateDisable','preEnable','permanent','ovLat','ovLong']
MPH=2.23694

def episodes_from_messages(ev, evt):
    # An episode starts at the first onroadEvents message that has the event and ends at the next message that doesn't.
    names_at=collections.defaultdict(set)
    for row in ev: names_at[row[0]].add(row[1])
    times=sorted(set(evt))
    out={}
    if not times: return out
    last=max(times)
    for name in sorted(set(row[1] for row in ev)):
        eps=[]; start=None
        for t in times:
            if name in names_at.get(t, ()):
                if start is None: start=t
            elif start is not None:
                eps.append((start,t)); start=None
        if start is not None: eps.append((start,last))
        out[name]=eps
    return out

def episodes_from_rows(ev, gap=1.1):
    # Old extracts: no message times, so merge rows less than gap seconds apart.
    by=collections.defaultdict(list)
    for row in ev: by[row[1]].append(row[0])
    out={}
    for name,ts in by.items():
        ts=sorted(ts)
        eps=[]; start=prev=ts[0]
        for t in ts[1:]:
            if t-prev<gap: prev=t
            else:
                eps.append((start,prev)); start=prev=t
        eps.append((start,prev))
        out[name]=eps
    return out

def event_episodes(D):
    if 'evt' in D: return episodes_from_messages(D['ev'], D['evt']), False
    return episodes_from_rows(D['ev']), True

def event_summary(D):
    ev=D['ev']
    if not ev: return []
    eps,fallback=event_episodes(D)
    lines=[]
    if fallback:
        lines.append("  (old extract without 'evt': episodes merged from rows <1.1 s apart; rerun extract.py for exact durations)")
    first_row={}
    for row in ev: first_row.setdefault(row[1], row)
    for name,el in sorted(((n,e) for n,e in eps.items() if e), key=lambda x:x[1][0][0]):
        start=el[0][0]
        durs=[b-a for a,b in el]
        flags=[n for n,f in zip(FLAG_NAMES, first_row[name][2:]) if f]
        lines.append(f"  {name:32s} first {start/60:5.2f}m  episodes {len(el)}  total {sum(durs):6.1f}s  longest {max(durs):6.1f}s {flags}")
    return lines

def edge_times(D):
    # Times where sd enabled, cc latActive or cc longActive changes value between consecutive rows.
    out=set()
    for key,idx in (('sd',2),('cc',2),('cc',3)):
        rows=D.get(key,[])
        for a,b in zip(rows,rows[1:]):
            if a[idx]!=b[idx]: out.add(float(b[0]))
    return sorted(out)

def tx_block_episodes(D, edge_window=1.0, gap=0.5):
    base={}; incs=[]; prev_t=None; k=0
    for row in D.get('ps',[]):
        t=row[0]
        k=k+1 if t==prev_t else 0
        prev_t=t
        val=row[3]
        if k in base and val>base[k]: incs.append((t,val-base[k]))
        base[k]=val
    incs.sort(key=lambda x:x[0])
    eps=[]
    for t,n in incs:
        if eps and t-eps[-1]['end']<=gap:
            eps[-1]['end']=t; eps[-1]['added']+=n
        else: eps.append({'start':t,'end':t,'added':n})
    cs=D.get('cs',[])
    edges=edge_times(D)
    for e in eps:
        if cs: e['speed']=min(cs,key=lambda r:abs(r[0]-e['start']))[1]
        else: e['speed']=None
        e['edge_t']=None; e['dist']=None; e['edge']=False
        for x in edges:
            d=0.0 if e['start']<=x<=e['end'] else min(abs(x-e['start']),abs(x-e['end']))
            if e['dist'] is None or d<e['dist']: e['edge_t']=x; e['dist']=d
        if e['dist'] is not None: e['edge']=e['dist']<=edge_window
    return eps

def tx_block_summary(D):
    if not D.get('ps',[]): return []
    eps=tx_block_episodes(D)
    lines=[]
    for e in eps:
        sp="speed   n/a" if e['speed'] is None else f"speed {e['speed']*MPH:5.1f} mph"
        ne="none" if e['edge_t'] is None else f"{e['edge_t']/60:.2f}m ({e['dist']:.2f} s)"
        lines.append(f"  t={e['start']/60:6.2f}m  +{e['added']} blocks  {sp}  nearest engage/disengage {ne}  {'edge' if e['edge'] else 'AWAY'}")
    lines.append(f"  {len(eps)} episodes, {sum(1 for e in eps if not e['edge'])} away from edges")
    return lines

def main(path):
    D=json.load(open(path))
    MPH=2.23694
    cs=D['cs']; T=np.array([r[0] for r in cs]); v=np.array([r[1] for r in cs]); a=np.array([r[2] for r in cs])
    gasP=np.array([r[3] for r in cs]); brkP=np.array([r[4] for r in cs]); strP=np.array([r[5] for r in cs]); strT=np.array([r[6] for r in cs])
    vc=np.array([r[8] for r in cs]); cru_av=np.array([r[10] for r in cs])
    print(f"duration {T[-1]/60:.1f} min, max speed {v.max()*MPH:.0f} mph, gear set {set(r[15] for r in cs)}")
    print("faults: steerTemp", sum(r[12] for r in cs), "steerPerm", sum(r[13] for r in cs), "accFaulted", sum(r[14] for r in cs), "cruise avail frac", cru_av.mean().round(3))
    sd=D['sd']; st=np.array([r[0] for r in sd]); en=np.array([r[2] for r in sd])
    print("experimental", collections.Counter(r[3] for r in sd), "personality", collections.Counter(r[4] for r in sd))
    print("states", collections.Counter(r[1] for r in sd))
    # engagement segments
    def at(tq, arrT, arr):
        i=min(np.searchsorted(arrT,tq),len(arr)-1); return arr[i]
    ev=D['ev']
    chg=np.flatnonzero(np.diff(en.astype(int)))+1
    print("\n== engagements ==")
    eng_time=0; prev=None
    for i in chg:
        t=st[i]
        if en[i]:
            prev=t
            vs=at(t,T,v)*MPH
            # vCruise in km/h
            print(f"ENGAGE  t={t/60:5.2f}m speed {vs:5.1f} mph  setspeed@+0.5s {at(t+0.5,T,vc)*0.621371:5.1f} mph @+2s {at(t+2,T,vc)*0.621371:5.1f} mph")
        else:
            if prev is not None: eng_time+=t-prev
            near=[e for e in ev if abs(e[0]-t)<0.6 and (e[5] or e[6] or e[7] or e[3])]
            names=sorted(set(e[1] for e in near))
            win=(T>=t-1.0)&(T<=t+0.05)
            print(f"DISENG  t={t/60:5.2f}m speed {at(t,T,v)*MPH:5.1f} mph  brake={brkP[win].any()} gas={gasP[win].any()} events={names}")
    if en[-1] and prev is not None: eng_time+=st[-1]-prev
    print(f"engaged {eng_time/60:.1f} of {T[-1]/60:.1f} min ({eng_time/T[-1]*100:.0f}%)")
    tx=tx_block_summary(D)
    if tx:
        print("\n== panda TX blocks ==")
        for line in tx: print(line)
    print("\n== events (first time, episodes, total and longest s) ==")
    for line in event_summary(D): print(line)
    print("\n== errors ==")
    for t,s in D['err'][:8]: print(f"  {t/60:.2f}m", s[:300].replace('\n',' | '))
    lv=collections.Counter()
    for t,s in D['logs']:
        try: j=json.loads(s); key=(j.get('levelnum'), str(j.get('msg'))[:120], j.get('ctx',{}).get('daemon') if isinstance(j.get('ctx'),dict) else '')
        except Exception: key=('?',s[:120],'')
        lv[key]+=1
    print("== warn/error log lines ==")
    for k,n in lv.most_common(25): print(f"  {n:4d} {k}")

if __name__ == "__main__": main(sys.argv[1])
