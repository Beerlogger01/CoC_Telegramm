"""One CWL observation, using one attack per player and best stars per base."""
def inspect_side(side, other, size):
    score = side.get("stars")
    result = {"name": side.get("name"), "score": score if type(score) is int and 0 <= score <= 3*size else None}
    members, targets = side.get("members") or [], other.get("members") or []
    defenders = {p["tag"]: p for p in targets if p.get("tag")}
    if len(members) != size or len({p.get("tag") for p in members if p.get("tag")}) != size:
        return result
    unused, attacks, best = [], [], {}
    for member in members:
        hits = member.get("attacks") or []
        if not hits:
            unused.append(member.get("name") or member["tag"])
            continue
        if len(hits) != 1:
            return result
        hit = hits[0]
        tag, stars = hit.get("defenderTag"), hit.get("stars")
        if not tag or type(stars) is not int or not 0 <= stars <= 3:
            return result
        best[tag] = max(best.get(tag, 0), stars)
        attacks.append({"name": member.get("name") or member["tag"], "stars": stars,
                        "th": member.get("townhallLevel") or member.get("townHallLevel"),
                        "targetTH": defenders.get(tag, {}).get("townhallLevel") or defenders.get(tag, {}).get("townHallLevel")})
    if side.get("attacks") != len(attacks) or sum(best.values()) != result["score"]:
        return result
    result.update(unused=unused, attacks=attacks)
    if len(defenders) == size and best.keys() <= defenders.keys():
        gains = sorted((3-best.get(tag, 0) for tag in defenders), reverse=True)
        result["maximum"] = result["score"] + sum(gains[:len(unused)])
    return result
