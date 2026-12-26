"""Stands in for numba, a 100 MB speed-up tool. The five small librosa helpers Beat Finder
reaches are already whole-array numpy, so they run as they are and give the same numbers."""
import functools

__version__ = "0"


def _plain(*args, **options):
    if len(args) == 1 and callable(args[0]) and not options:
        return args[0]
    return lambda f: f


jit = njit = _plain


def vectorize(*args, **options):
    def wrap(f):
        @functools.wraps(f)
        def run(*x):
            if len(x) == f.__code__.co_argcount:
                return f(*x)
            x[-1][...] = f(*x[:-1])  # numpy style: the last one is where the answer goes
            return x[-1]
        return run
    return wrap(args[0]) if len(args) == 1 and callable(args[0]) and not options else wrap


def _unused(*args, **options):
    def wrap(f):
        def run(*x, **k):
            raise NotImplementedError(f"{f.__name__} needs the full numba")
        return functools.wraps(f)(run)
    return wrap(args[0]) if len(args) == 1 and callable(args[0]) and not options else wrap


guvectorize = stencil = _unused


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    import numpy
    return getattr(numpy, name)