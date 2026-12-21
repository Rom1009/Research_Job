import numpy as np

def _zscore(x: np.ndarray) -> np.ndarray:
    std = x.std()
    return (x - x.mean()) / std if std > 1e-12 else np.zeros_like(x)

def _rrf_scores(orders: list[np.ndarray], n: int, k: int = 10) -> np.ndarray:
    rrf = np.zeros(n, dtype=float)
    for order in orders:
        for rank, idx in enumerate(order):
            rrf[idx] += 1.0 / (k + rank + 1)
    return rrf