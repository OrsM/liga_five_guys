"""The ideas for the engine that tools/replay.py judges: {name: the changes to its source, (file of core/, text, text in its place)}. An idea is tried by adding a line here; one that wins is made in core/ and taken out."""

BETA, FIRST = "beta=max(0.0, float(slope))", "H, BACK, RIDGE, WEEK, GAP = 6, 3,"

IDEAS: dict[str, list[tuple[str, str, str]]] = {
    "money x0.5": [("plan.py", BETA, "beta=0.5 * max(0.0, float(slope))")],
    "money x2": [("plan.py", BETA, "beta=2 * max(0.0, float(slope))")],
    "men at their price in 14 days": [("plan.py", "7 * horizon))", "min(14, 7 * horizon)))")],
    "men at their price in 28 days": [("plan.py", "7 * horizon))", "min(28, 7 * horizon)))")],
    "horizon 4": [("forecast.py", FIRST, "H, BACK, RIDGE, WEEK, GAP = 4, 3,")],
    "horizon 8": [("forecast.py", FIRST, "H, BACK, RIDGE, WEEK, GAP = 8, 3,")],
    "points: ridge 30": [("forecast.py", "sum((a for _, a, _ in parts), RIDGE *", "sum((a for _, a, _ in parts), 30 *")],
    "points: no value": [("forecast.py", "np.sqrt(value[rows] / 1e6)", "0 * value[rows]")],
    "points: news as strong far ahead": [("forecast.py", "= a / of[:, None], of, 1.0", "= a, of, 1.0")],
    "prices: ridge 300": [("forecast.py", "np.linalg.solve(A + RIDGE *", "np.linalg.solve(A + 300 *")],
    "prices: dear as cheap": [("forecast.py", "np.concatenate([x, x * self.series[t][:, who, :1]], 2)", "np.concatenate([x, 0 * x], 2)")],
    "prices: stay": [("forecast.py", "then = path[-1] * (1 + change[:, 0])", "then = path[-1] * (1 + 0 * change[:, 0])")],
    "auctions: all listings alike": [("clearing.py", "w = np.exp(far.min() - far)", "w = np.ones(len(X))")],
    "auctions: narrower": [("clearing.py", "len(X) ** -0.2", "len(X) ** -0.2 / 2")],
}
