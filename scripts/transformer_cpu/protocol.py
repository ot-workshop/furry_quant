"""Frozen controls shared by the offline runner and the PyTorch worker."""

from itertools import product

FAMILIES = ("momentum", "mean_reversion", "low_volatility")
WINDOWS = (2, 3)
DIRECTIONS = ("original", "reverse")
TOKEN_GROUPS = ((1, 2, 3), (4, 5), (6, 7))
LEGAL = tuple(product(*TOKEN_GROUPS))
FIXED_ORDER = ((1, 4, 6), (1, 5, 7), (2, 4, 7), (2, 5, 6), (3, 4, 6), (3, 5, 7))
SEEDS = (20261201, 20261202)
SLOTS = 6
SEARCH_SECONDS = 30
PENALTY = -1.0
TORCH_VERSION = "2.7.1+cpu"
ARCHITECTURE = {"layers": 2, "width": 24, "heads": 4, "feedforward": 48, "dropout": 0.0, "lr": 0.003}
THREAD_ENV = dict.fromkeys(("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"), "1")
FROZEN_PLAN = "rolling-d2d1977ed1919dcbeeb7df19168fe1c24281f3f906cfae1d61fbb9ae8fc5a2d9"
