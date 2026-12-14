"""Compare feasible alternatives without adding unlike units or inventing weights."""


def rank(rows, priorities, directions):
    """Return a deterministic lexicographic winner and all non-dominated tokens."""
    if not priorities or set(priorities)!=set(directions) or len(priorities)!=len(directions):
        raise ValueError("优先顺序必须恰好包含每个指标一次。")
    feasible = [r for r in rows if not r["errors"]]
    if not feasible:
        return None, set()

    def score(row):
        return tuple(row[key]*directions[key] for key in priorities)

    def dominates(first, second):
        a,b = score(first),score(second)
        return a != b and all(x<=y for x,y in zip(a,b))

    winner = min(feasible,key=lambda r:(score(r),r["token"]))
    frontier = {r["token"] for r in feasible if not any(dominates(other,r) for other in feasible)}
    return winner["token"],frontier
