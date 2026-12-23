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
    "points: no value": [("forecast.py", "np.concatenate([value ** 0.25, np.sqrt(value), value / 100,", "np.concatenate([0 * value, 0 * value, 0 * value,")],
    "points: news as strong far ahead": [("forecast.py", "a / np.minimum(r, H)[:, None]", "a")],
    "prices: ridge 300": [("forecast.py", "RIDGE * np.eye(8)", "300 * np.eye(8)")],
    "prices: dear as cheap": [("forecast.py", "np.concatenate([m, m * x[:, None]], 1)", "np.concatenate([m, 0 * m * x[:, None]], 1)")],
    "prices: stay": [("forecast.py", "then = path[-1] * (1 + change[:, 0])", "then = path[-1] * (1 + 0 * change[:, 0])")],
    "auctions: all listings alike": [("clearing.py", "w = np.exp(far.min() - far)", "w = np.ones(len(X))")],
    "auctions: narrower": [("clearing.py", "len(X) ** -0.2", "len(X) ** -0.2 / 2")],
    "search wider": [("decide.py", "0.05, 3, 15", "0.05, 8, 40")],
    "bids at what we get later too": [("plan.py", "add * max(1.0, after)", "add * (1.0 + after)")],
    "points: stars as the others": [("forecast.py", "good[i, k], a[:, :1] * good[i, k], ", "good[i, k], ")],
    "prices: fit by root of value": [("forecast.py", 'np.exp(self.logs[t - WEEK]) / 1e6]', "np.exp(self.logs[t - WEEK] / 2) / 1e3]")],
    "prices: each man alike": [("forecast.py", 'np.exp(self.logs[t - WEEK]) / 1e6]', "np.exp(0 * self.logs[t - WEEK])]")],
    "points: no recent form": [("forecast.py", "(Q - np.concatenate([0 * Q[:H], Q[:-H]]))", "(0 * Q)")],
    "points: a game of this season alone": [("forecast.py", "(self.before[known][:, 1:] > 0)", "0")],
}
