"""VPT linking distance: a recording made with the panel's AUTO distance re-derives it per movie in batch.

The panel pre-fills the max linking distance from THIS movie's bead motion (auto_linking_distance_um). Replaying
the recorded movie's number onto another movie linked neighbouring beads together on the expert VPT set (1.0 um
against ~10 nm/frame motion: viscosity 5-300x low). An explicit user value is still replayed as recorded.
"""
import numpy as np
import pytest

pd = pytest.importorskip('pandas')
pytest.importorskip('scipy')

pytestmark = pytest.mark.core


def _movie(n=12, size=64, seed=0):
    rng = np.random.default_rng(seed)
    centres = [(16.0, 16.0), (16.0, 46.0), (46.0, 20.0), (44.0, 44.0)]
    yy, xx = np.mgrid[:size, :size]
    frames, rows = [], []
    for t in range(n):
        img = np.full((size, size), 100.0)
        for i, (cy, cx) in enumerate(centres):
            y, x = cy + rng.normal(0, 0.3), cx + rng.normal(0, 0.3)
            img += 3000.0 * np.exp(-((yy - y) ** 2 + (xx - x) ** 2) / (2 * 1.5 ** 2))
            rows.append(dict(frame=t, object_id=i, y_um=y * 0.1, x_um=x * 0.1, area_um2=0.05))
        frames.append(img + rng.normal(0, 5, img.shape))
    return np.asarray(frames, np.float32), pd.DataFrame(rows)


def _replay(params, stack, det, monkeypatch):
    from pycat.batch.steps import vpt_steps
    from pycat.kernel import OperationService
    seen = {}
    orig = OperationService.produce

    def produce(op_id, inputs, p=None):
        if op_id == 'vpt.link_beads':
            seen.update(p)
        return orig(op_id, inputs, p)
    monkeypatch.setattr(OperationService, 'produce', staticmethod(produce))
    monkeypatch.setattr(vpt_steps, '_bead_stack', lambda state, path: stack)
    monkeypatch.setattr(vpt_steps, '_vpt_mpx', lambda state: 0.1)

    class _DI:
        data_repository = {}

        def set_data(self, k, v):
            self.data_repository[k] = v
    state = {'vpt_detections': det, 'data_instance': _DI()}
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        vpt_steps.replay_vpt_link_trajectories(state, Path(d) / 'm.tif', params, Path(d))
    return seen['max_linking_distance_um']


def test_auto_distance_is_rederived_for_the_movie(monkeypatch):
    from pycat.toolbox.vpt.linking import auto_linking_distance_um
    stack, det = _movie()
    expected = auto_linking_distance_um(stack, det, microns_per_pixel=0.1, k=2.5)['linking_distance_um']
    assert np.isfinite(expected) and expected < 1.0
    used = _replay({'linker': 'bayesian', 'max_linking_distance_um': 1.0, 'link_distance_auto': True,
                    'link_k': 2.5}, stack, det, monkeypatch)
    assert used == expected


def test_an_explicit_distance_is_replayed_as_recorded(monkeypatch):
    stack, det = _movie()
    used = _replay({'linker': 'bayesian', 'max_linking_distance_um': 0.7}, stack, det, monkeypatch)
    assert used == 0.7


def test_the_estimate_reads_only_the_frames_it_uses():
    from pycat.toolbox.vpt.linking import auto_linking_distance_um, estimate_linking_distance_um
    stack, det = _movie(n=12)
    f0 = int(det['frame'].min()); sub = det[det['frame'] == f0]
    full = estimate_linking_distance_um(stack, coords_by_frame={f0: list(zip(sub['y_um'] / 0.1, sub['x_um'] / 0.1))},
                                        microns_per_pixel=0.1, k=2.5)
    assert auto_linking_distance_um(stack, det, microns_per_pixel=0.1, k=2.5)['linking_distance_um'] == \
        round(full['linking_distance_um'], 3)
