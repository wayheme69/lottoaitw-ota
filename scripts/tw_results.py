#!/usr/bin/env python3
"""tw_results.py — robot LOTTO AI TW : derniers tirages du 威力彩 et du 大樂透,
avec le vrai gain par billet et le nombre de gagnants de chaque rang, le prochain tirage et le prochain jackpot.
Écrit tw_results.json (lu par l'app). Aucun tirage inventé : si aucune source ne répond, le fichier n'est pas modifié.

Sources :
 1. API officielle de 台灣彩券 (api.taiwanlottery.com). Depuis le 02/12/2026 elle répond 403 hors de Taïwan.
 2. Secours : lotto.auzonet.com (numéros + gagnants + gains de chaque rang), numéros recoupés avec
    pilio.idv.tw. Si les deux sites ne donnent pas les mêmes numéros pour une même date : erreur, rien n'est écrit.
Les tirages déjà publiés dans tw_results.json sont gardés (fusion), jamais réécrits par la source de secours."""
import html, json, os, re, sys, urllib.request
from datetime import date, timedelta

API = "https://api.taiwanlottery.com/TLCAPIWeB/Lottery"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
KEEP = 30
OUT = "tw_results.json"
# clé : (chemin API, champ API, code du jeu, boules, boules 2e zone, bonus dans la même urne, rangs,
#        dossier auzonet, page pilio, jours de tirage (lundi = 0))
GAMES = {
    "superlotto638": ("SuperLotto638Result", "superLotto638Res", 5134, 38, 8, False, [
        ("6+1", "super638JackpotAssign"), ("6", "super638SecondAssign"), ("5+1", "super638ThirdAssign"),
        ("5", "super638FourthAssign"), ("4+1", "super638FifthAssign"), ("4", "super638SixthAssign"),
        ("3+1", "super638SeventhAssign"), ("2+1", "super638EighthAssign"), ("3", "super638NinthAssign"),
        ("1+1", "super638NormalAssign")], "power", "lto", (0, 3)),
    "lotto649": ("Lotto649Result", "lotto649Res", 5118, 49, 49, True, [
        ("6", "jackpotAssign"), ("5+1", "secondAssign"), ("5", "thirdAssign"), ("4+1", "fourthAssign"),
        ("4", "fifthAssign"), ("3+1", "sixthAssign"), ("2+1", "seventhAssign"), ("3", "normalAssign")],
        "biglotto", "ltobig", (1, 4)),
}

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()

def get(url):
    d = json.loads(fetch(url))
    if d.get("rtCode") != 0: raise RuntimeError(f"{url}: rtCode {d.get('rtCode')} {d.get('rtMsg')}")
    return d["content"]

def months_back(n):
    y, m = date.today().year, date.today().month
    for _ in range(n):
        yield y, m
        m -= 1
        if m == 0: y, m = y - 1, 12

def check(key, main, bonus, ctx):
    _, _, _, pool, bpool, same, *_ = GAMES[key]
    assert len(main) == 6 and len(set(main)) == 6 and all(1 <= v <= pool for v in main), ctx
    assert len(bonus) == 1 and 1 <= bonus[0] <= bpool and (not same or bonus[0] not in main), ctx

# ---------- 1. API officielle ----------
def official(key):
    path, res, _, _, _, _, tiers, *_ = GAMES[key]
    out = {}
    for y, m in months_back(5):
        for x in get(f"{API}/{path}?period&month={y:04d}-{m:02d}&pageNum=1&pageSize=50").get(res) or []:
            nums = x["drawNumberSize"]
            assert len(nums) == 7, x
            main, bonus = sorted(nums[:6]), nums[6:7]
            check(key, main, bonus, x)
            payouts, winners = {}, {}
            for k, f in tiers:
                a = x.get(f) or {}
                winners[k] = a.get("winnerCount")
                payouts[k] = a.get("perPrize") if (a.get("winnerCount") or 0) > 0 and (a.get("perPrize") or 0) > 0 else None
            published = sum(w or 0 for w in winners.values()) > 0
            out[x["period"]] = {"date": x["lotteryDate"][:10], "draw": x["period"], "numbers": main, "bonus": bonus,
                                "payouts": payouts if published else None, "winners": winners if published else None}
        if len(out) >= KEEP: break
    assert out, f"{key}: aucun tirage"
    return out

def official_next():
    nxt = {}
    nd = {x["gameCode"]: x for x in get(f"{API}/NextDrawDate")["nextDrawDateList"]}
    jp = {x["gameCode"]: x for x in get(f"{API}/Jackpot")["jackpotList"]}
    for k, g in GAMES.items():
        code = g[2]; d = nd.get(code, {}).get("drawDate") or ""
        j = jp.get(code, {})
        nxt[k] = {"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 else None,
                  "jackpot": float(int(j["jackpot"])) if j.get("isShow") and (j.get("jackpot") or "").isdigit() else None}
    return nxt

# ---------- 2. Secours : auzonet (+ contrôle pilio) ----------
def text(raw):
    s = raw.decode("utf-8", "replace")
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s)))

AUZ = re.compile(r"(\d{9}) (\d{4}-\d{2}-\d{2}) \(星期.\) 落球順序： ((?:\d{2} ){6})大小順序： ((?:\d{2} ){6})(\d{2}) \$[\d,]+ "
                 r"獎 項 (?:\S+ )+?中獎注數 ((?:[\d,]+ )+)獎金分配 \(每注\) ((?:\$[\d,]+ ?)+)")

def auzonet(key, months=2):
    tiers, folder = GAMES[key][6], GAMES[key][7]
    keys = [k for k, _ in tiers]
    # auzonet affiche les 2 derniers rangs du 威力彩 dans l'ordre inverse de l'API officielle (1+1 puis 3) —
    # vérifié sur 18 tirages officiels de 2026
    if key == "superlotto638": keys[-2], keys[-1] = keys[-1], keys[-2]
    out = {}
    for y, m in months_back(months):
        t = text(fetch(f"https://lotto.auzonet.com/{folder}/list_{y}_{m}.html"))
        for g in AUZ.finditer(t):
            period, day = int(g.group(1)), g.group(2)
            fall = sorted(int(v) for v in g.group(3).split())
            main = [int(v) for v in g.group(4).split()]
            bonus = [int(g.group(5))]
            assert main == fall, (key, day, "ordre de tirage / ordre croissant différents")
            check(key, main, bonus, (key, day))
            counts = [int(v.replace(",", "")) for v in g.group(6).split()]
            prizes = [int(v.replace(",", "").lstrip("$")) for v in g.group(7).split()]
            assert len(counts) == len(tiers) == len(prizes), (key, day, counts, prizes)
            by = {k: (c, p) for k, c, p in zip(keys, counts, prizes)}
            winners = {k: by[k][0] for k, _ in tiers}
            payouts = {k: (by[k][1] if by[k][0] > 0 and by[k][1] > 0 else None) for k, _ in tiers}
            published = sum(counts) > 0
            out[period] = {"date": day, "draw": period, "numbers": main, "bonus": bonus,
                           "payouts": payouts if published else None, "winners": winners if published else None}
    assert out, f"{key}: aucun tirage chez auzonet"
    return out

PIL = re.compile(r"(\d{2})/(\d{2}) (\d{2})\(.\) ((?:\d{2}, ){5}\d{2}) (\d{2})")

def pilio(key):
    """{date: (numéros, bonus)} + jackpot annoncé, d'après pilio.idv.tw (contrôle des numéros d'auzonet)."""
    t = text(fetch(f"https://www.pilio.idv.tw/{GAMES[key][8]}/list.asp"))
    rows = {}
    for g in PIL.finditer(t):
        day = f"20{g.group(3)}-{g.group(1)}-{g.group(2)}"
        rows[day] = ([int(v) for v in g.group(4).split(", ")], [int(g.group(5))])
    j = re.search(r"頭彩獎金累積:\s*([\d.]+)\s*億", t)
    return rows, (float(j.group(1)) * 1e8 if j else None)

def next_day(last, weekdays):
    d = date.fromisoformat(last) + timedelta(days=1)
    while d.weekday() not in weekdays: d += timedelta(days=1)
    return d.isoformat()

def backup(key, old):
    """Tirages de secours fusionnés avec ceux déjà publiés ; renvoie (tirages, prochain)."""
    new = auzonet(key)
    rows, jackpot = {}, None
    try:
        rows, jackpot = pilio(key)
    except Exception as e:
        print(f"{key}: contrôle pilio indisponible :", e, file=sys.stderr)
    seen = 0
    for d in new.values():
        if d["date"] in rows:
            assert rows[d["date"]] == (d["numbers"], d["bonus"]), f"{key} {d['date']}: auzonet {d['numbers']}+{d['bonus']} ≠ pilio {rows[d['date']]}"
            seen += 1
    print(f"{key}: secours auzonet {len(new)} tirages, {seen} recoupés avec pilio", file=sys.stderr)
    merged = {d["draw"]: d for d in old}
    for p, d in new.items():
        cur = merged.get(p)
        if cur is None:
            # un tirage jamais publié : on exige le recoupement si pilio a répondu
            assert not rows or d["date"] in rows, f"{key} {d['date']}: tirage absent de pilio"
            merged[p] = d
        else:
            assert (cur["numbers"], cur["bonus"], cur["date"]) == (d["numbers"], d["bonus"], d["date"]), f"{key} {p}: désaccord avec le tirage déjà publié"
            if not cur.get("winners") and d.get("winners"): merged[p] = d      # gains publiés après coup
    last = max(d["date"] for d in merged.values())
    # le jackpot annoncé par pilio ne vaut que si sa page montre bien le dernier tirage
    ok = bool(rows) and max(rows) == last
    return merged, {"date": next_day(last, GAMES[key][9]), "jackpot": jackpot if ok else None}

def main():
    old = {}
    if os.path.exists(OUT):
        try: old = json.load(open(OUT, encoding="utf-8"))
        except Exception: old = {}
    feed, nxt, src = {}, {}, "officiel"
    try:
        got = {k: official(k) for k in GAMES}
        try: nxt = official_next()
        except Exception as e: print("next/jackpot indisponibles :", e, file=sys.stderr)
    except Exception as e:
        print("API officielle indisponible →", e, "→ source de secours", file=sys.stderr)
        src, got = "secours", {}
        for k in GAMES:
            got[k], nxt[k] = backup(k, old.get(k) or [])
    for k in GAMES:
        feed[k] = sorted(got[k].values(), key=lambda d: (d["date"], d["draw"]), reverse=True)[:KEEP]
        assert feed[k], f"{k}: aucun tirage"
        # jamais de retour en arrière par rapport à ce qui est déjà publié
        if old.get(k): assert feed[k][0]["date"] >= old[k][0]["date"], f"{k}: plus ancien que le fichier publié"
    feed["next"] = nxt
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, indent=1)
    print("source :", src, file=sys.stderr)
    for k in GAMES: print(k, len(feed[k]), feed[k][0]["date"], feed[k][0]["numbers"], feed[k][0]["bonus"], file=sys.stderr)
    print("next", nxt, file=sys.stderr)

if __name__ == "__main__":
    main()
