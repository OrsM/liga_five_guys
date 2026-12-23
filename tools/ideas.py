"""The ideas for the engine that tools/replay.py judges: {name: the changes to its source, (file of core/, text, text in its place)}. An idea is tried by adding a line here; one that wins is made in core/ and taken out."""

BETA, FIRST = "after = left / horizon", "H, RIDGE, WEEK, GAP = 6,"

IDEAS: dict[str, list[tuple[str, str, str]]] = {
    "money x0.5": [("plan.py", BETA, "after = left / horizon / 2")],
    "money x2": [("plan.py", BETA, "after = left / horizon * 2")],
    "men at their price in 14 days": [("plan.py", "7 * horizon))", "min(14, 7 * horizon)))")],
    "men at their price in 28 days": [("plan.py", "7 * horizon))", "min(28, 7 * horizon)))")],
    "horizon 4": [("forecast.py", FIRST, "H, RIDGE, WEEK, GAP = 4,")],
    "horizon 8": [("forecast.py", FIRST, "H, RIDGE, WEEK, GAP = 8,")],
    "points: ridge 30": [("forecast.py", "RIDGE * np.eye(X.shape[1])", "30 * np.eye(X.shape[1])")],
    "points: no value": [("forecast.py", "np.sqrt(value[:, known, None] / 1e6)", "0 * value[:, known, None]")],
    "points: news as strong far ahead": [("forecast.py", "a / np.minimum(r, H)[:, None]", "a")],
    "prices: ridge 300": [("forecast.py", "RIDGE * np.eye(8)", "300 * np.eye(8)")],
    "prices: dear as cheap": [("forecast.py", "np.concatenate([m, m * x[:, None]], 1)", "np.concatenate([m, 0 * m * x[:, None]], 1)")],
    "prices: stay": [("forecast.py", "then = path[-1] * (1 + change[:, 0])", "then = path[-1] * (1 + 0 * change[:, 0])")],
    "auctions: all listings alike": [("clearing.py", "w = np.exp(far.min() - far)", "w = np.ones(len(X))")],
    "auctions: narrower": [("clearing.py", "len(X) ** -0.2", "len(X) ** -0.2 / 2")],
    "search wider": [("decide.py", "0.05, 3, 15", "0.05, 8, 40")],
    "bids at what we get later too": [("plan.py", "add * max(1.0, after)", "add * (1.0 + after)")],
}
