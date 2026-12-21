#!/usr/bin/env python3
"""App-free regressions for output sinks and delayed TOP frame export."""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "td"))

from noisemaker.runtime.frame_export import FrameExportQueue  # noqa: E402
from noisemaker.runtime.sink import SinkManager  # noqa: E402
from noisemaker.runtime import td_frame_export  # noqa: E402
from noisemaker.runtime.pipeline import Pipeline  # noqa: E402
from noisemaker.runtime.nm_renderer import NMRenderer  # noqa: E402


class RecordingSink:
    def __init__(self, *, accepted=True, fail_submit=False):
        self.configurations = []
        self.submissions = []
        self.closes = []
        self.accepted = accepted
        self.fail_submit = fail_submit

    def configure(self, descriptor):
        self.configurations.append(descriptor.copy())

    def submit(self, texture, timestamp):
        if self.fail_submit:
            raise RuntimeError("submit failed")
        self.submissions.append((texture, timestamp))
        return self.accepted

    def close(self, options=None):
        self.closes.append(options)


class DeferringSink:
    def __init__(self, *, defer=False, fail_defer=False, use_camel_case=False):
        self.defer = defer
        self.fail_defer = fail_defer
        if use_camel_case:
            self.deferRender = self._defer
        else:
            self.defer_render = self._defer

    def configure(self, descriptor):
        pass

    def submit(self, texture, timestamp):
        return True

    def close(self, options=None):
        pass

    def _defer(self):
        if self.fail_defer:
            raise RuntimeError("defer probe failed")
        return self.defer


class SinkManagerTests(unittest.TestCase):
    def test_configuration_submission_removal_and_failure_are_isolated(self):
        errors = []
        manager = SinkManager(on_error=lambda error, sink: errors.append((str(error), sink)))
        accepted = RecordingSink()
        dropped = RecordingSink(accepted=False)
        failed = RecordingSink(fail_submit=True)
        remove_accepted = manager.add(accepted)
        manager.add(dropped)
        manager.add(failed)

        descriptor = {"width": 4, "height": 2}
        manager.configure(descriptor)
        manager.submit("top", 12.5)

        self.assertEqual(accepted.configurations, [descriptor])
        self.assertEqual(accepted.submissions, [("top", 12.5)])
        self.assertEqual(manager.stats[accepted], {"accepted": 1, "dropped": 0, "failed": 0})
        self.assertEqual(manager.stats[dropped], {"accepted": 0, "dropped": 1, "failed": 0})
        self.assertEqual(manager.stats[failed], {"accepted": 0, "dropped": 0, "failed": 1})
        self.assertEqual(errors, [("submit failed", failed)])

        remove_accepted()
        remove_accepted()
        self.assertEqual(accepted.closes, [None])
        self.assertNotIn(accepted, manager.stats)
        manager.close({"backend_lost": True})
        self.assertEqual(dropped.closes, [{"backend_lost": True}])
        self.assertEqual(failed.closes, [{"backend_lost": True}])

    def test_late_sink_is_configured_and_invalid_or_duplicate_sinks_are_rejected(self):
        manager = SinkManager()
        manager.configure({"width": 8})
        sink = RecordingSink()

        manager.add(sink)

        self.assertEqual(sink.configurations, [{"width": 8}])
        with self.assertRaises(ValueError):
            manager.add(sink)
        with self.assertRaises(TypeError):
            manager.add(object())

    def test_should_defer_render_delegates_removes_and_isolates_failures(self):
        errors = []
        manager = SinkManager(on_error=lambda error, sink: errors.append((str(error), sink)))
        self.assertFalse(manager.should_defer_render())
        self.assertFalse(manager.shouldDeferRender())

        standard_sink = RecordingSink()
        manager.add(standard_sink)
        self.assertFalse(manager.should_defer_render())

        defer_sink = DeferringSink(defer=False)
        remove_defer_sink = manager.add(defer_sink)
        self.assertFalse(manager.should_defer_render())

        defer_sink.defer = True
        self.assertTrue(manager.should_defer_render())
        self.assertTrue(manager.shouldDeferRender())

        # Non-boolean truthy values must not trigger deferral
        defer_sink.defer = 1
        self.assertFalse(manager.should_defer_render())
        defer_sink.defer = "true"
        self.assertFalse(manager.should_defer_render())

        defer_sink.defer = True
        remove_defer_sink()
        self.assertFalse(manager.should_defer_render())

        camel_sink = DeferringSink(defer=True, use_camel_case=True)
        manager.add(camel_sink)
        self.assertTrue(manager.should_defer_render())

        throwing_sink = DeferringSink(fail_defer=True)
        manager.add(throwing_sink)
        camel_sink.defer = False
        self.assertFalse(manager.should_defer_render())
        self.assertEqual(errors, [("defer probe failed", throwing_sink)])
        self.assertEqual(manager.stats[throwing_sink]["failed"], 1)

        manager.close()
        self.assertFalse(manager.should_defer_render())


class FakeAdapter:
    def __init__(self):
        self.slots = []
        self.destroyed = []

    def create_slot(self, index, descriptor):
        slot = {"index": index, "descriptor": descriptor, "ready": False}
        self.slots.append(slot)
        return slot

    def begin(self, slot, texture, timestamp):
        slot.update(texture=texture, timestamp=timestamp)

    def poll(self, slot):
        return slot["ready"]

    def read(self, slot):
        return {"texture": slot["texture"]}

    def destroy_slot(self, slot):
        self.destroyed.append(slot)


class FrameExportQueueTests(unittest.TestCase):
    def test_bounded_queue_drops_when_full_then_reuses_a_completed_slot(self):
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        descriptor = {"width": 4, "height": 2}
        queue.configure(descriptor)
        completed = []

        self.assertTrue(queue.enqueue("a", 1.5, lambda *args: completed.append(args), "first"))
        self.assertTrue(queue.enqueue("b", 2.5, lambda *args: completed.append(args), "second"))
        self.assertFalse(queue.enqueue("c", 3.5, lambda *args: completed.append(args)))
        adapter.slots[0]["ready"] = True
        queue.poll()
        self.assertEqual(completed, [({"texture": "a"}, 1.5, "first")])
        self.assertTrue(queue.enqueue("c", 3.5, lambda *args: completed.append(args)))
        self.assertEqual(queue.stats, {
            "accepted": 3, "dropped": 1, "completed": 1, "failed": 0,
        })

        queue.close()
        queue.close()
        self.assertEqual(adapter.destroyed, adapter.slots)

    def test_adapter_and_slot_validation_match_the_shared_contract(self):
        with self.assertRaises(TypeError):
            FrameExportQueue(object())
        for slots in (1, 9, 2.5, True):
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                FrameExportQueue(FakeAdapter(), slots=slots)

    def test_teardown_counts_frames_still_in_flight_as_dropped(self):
        # Discarding a pending download is a drop in the shared queue contract: the
        # counters report the frames the caller lost, not only the ones it refused.
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        descriptor = {"width": 4, "height": 2}
        queue.configure(descriptor)
        completed = []

        self.assertTrue(queue.enqueue("a", 1.0, lambda *args: completed.append(args)))
        self.assertTrue(queue.enqueue("b", 2.0, lambda *args: completed.append(args)))
        adapter.slots[0]["ready"] = True
        queue.poll()
        self.assertEqual(len(completed), 1)

        # Reconfiguring destroys both slots: the delivered frame is completed, the
        # one still pending is dropped.
        queue.configure(descriptor)
        self.assertEqual(queue.stats, {
            "accepted": 2, "dropped": 1, "completed": 1, "failed": 0,
        })
        self.assertEqual(adapter.destroyed, adapter.slots[:2])
        self.assertEqual(len(adapter.slots), 4)

        # A backend loss abandons the slots instead of destroying them, and still
        # reports the in-flight frame it discarded.
        self.assertTrue(queue.enqueue("c", 3.0, lambda *args: completed.append(args)))
        queue.close({"backend_lost": True})
        self.assertEqual(queue.stats["dropped"], 2)
        self.assertEqual(len(adapter.destroyed), 2)


class FakeConnector:
    def __init__(self, owner):
        self.owner = owner
        self.source = None
        self.disconnects = 0

    def connect(self, source):
        self.source = source
        self.owner.width = source.width
        self.owner.height = source.height

    def disconnect(self):
        self.source = None
        self.disconnects += 1


class FakeTop:
    def __init__(self, name):
        self.name = name
        self.width = 0
        self.height = 0
        self.lock = False
        self.inputConnectors = [FakeConnector(self)]
        self.arrays = []
        self.numpy_calls = []
        self.cooks = []
        self.destroyed = 0

    def cook(self, force=False):
        self.cooks.append(force)

    def numpyArray(self, delayed=False):
        self.numpy_calls.append(delayed)
        result = self.arrays.pop(0) if self.arrays else None
        if isinstance(result, Exception):
            raise result
        return result

    def destroy(self):
        self.destroyed += 1


class FakeParent:
    def __init__(self):
        self.created = []

    def create(self, top_type, name):
        self.created.append(FakeTop(name))
        return self.created[-1]


class FakeSource:
    width = 2
    height = 2

    def numpyArray(self, delayed=False):
        return None


class PresentConnector:
    def __init__(self, owner):
        self.owner = owner
        self.source = None

    def connect(self, source):
        self.source = source


class PresentTop:
    def __init__(self, name):
        self.name = name
        self._connector = PresentConnector(self)

    @property
    def inputs(self):
        return [self._connector.source] if self._connector.source is not None else []

    @property
    def inputConnectors(self):
        return [self._connector]


class PresentOwner:
    def __init__(self):
        self.created = []

    def create(self, top_type, name):
        top = PresentTop(name)
        self.created.append(top)
        return top


class TouchDesignerFrameExportTests(unittest.TestCase):
    def test_delayed_readback_is_top_down_rgba8_with_requested_alpha_mode(self):
        parent = FakeParent()
        adapter = td_frame_export.TouchDesignerFrameExportAdapter(parent)
        descriptor = {
            "width": 2,
            "height": 2,
            "format": "rgba8unorm",
            "colorSpace": "srgb",
            "alphaMode": "premultiplied",
            "fps": 60,
        }
        with mock.patch.object(td_frame_export, "_td", return_value="nullTOP"):
            slot = adapter.create_slot(0, descriptor)

        # TouchDesigner returns row zero at the bottom. The exported byte stream is top-down.
        bottom_up = np.array([
            [[1.0, 0.5, 0.25, 0.5], [0.0, 1.0, 0.0, 1.0]],
            [[0.25, 0.5, 0.75, 0.25], [2.0, -1.0, 0.5, 1.0]],
        ], dtype=np.float32)
        slot["top"].arrays[:] = [None, None]

        adapter.begin(slot, FakeSource(), 12.5)
        self.assertTrue(slot["top"].lock)
        self.assertFalse(adapter.poll(slot))
        slot["top"].arrays.append(bottom_up)
        self.assertTrue(adapter.poll(slot))
        frame = adapter.read(slot)

        self.assertEqual((frame["width"], frame["height"], frame["row_stride"]), (2, 2, 8))
        self.assertEqual(list(frame["data"]), [
            16, 32, 48, 64, 255, 0, 128, 255,
            128, 64, 32, 128, 0, 255, 0, 255,
        ])
        self.assertTrue(all(slot["top"].numpy_calls))
        adapter.destroy_slot(slot)
        adapter.destroy_slot(slot)
        self.assertEqual(slot["top"].destroyed, 1)
        self.assertEqual(slot["top"].inputConnectors[0].disconnects, 1)

    def test_descriptor_and_source_extent_are_validated(self):
        parent = FakeParent()
        adapter = td_frame_export.TouchDesignerFrameExportAdapter(parent)
        descriptor = {
            "width": 2, "height": 2, "format": "rgba8unorm",
            "colorSpace": "srgb", "alphaMode": "straight", "fps": 60,
        }
        with mock.patch.object(td_frame_export, "_td", return_value="nullTOP"):
            slot = adapter.create_slot(0, descriptor)
        wrong_source = FakeSource()
        wrong_source.width = 3

        with self.assertRaisesRegex(ValueError, "extent"):
            adapter.begin(slot, wrong_source, 0)
        self.assertFalse(slot["top"].lock)
        with self.assertRaises(ValueError):
            adapter.create_slot(1, {**descriptor, "alphaMode": "invalid"})

    def test_poll_and_read_failures_release_the_adapter_slot_for_reuse(self):
        parent = FakeParent()
        adapter = td_frame_export.TouchDesignerFrameExportAdapter(parent)
        descriptor = {
            "width": 2, "height": 2, "format": "rgba8unorm",
            "colorSpace": "srgb", "alphaMode": "straight", "fps": 60,
        }
        with mock.patch.object(td_frame_export, "_td", return_value="nullTOP"):
            slot = adapter.create_slot(0, descriptor)
        top = slot["top"]
        top.arrays[:] = [None, RuntimeError("download failed")]
        adapter.begin(slot, FakeSource(), 0)
        with self.assertRaisesRegex(RuntimeError, "download failed"):
            adapter.poll(slot)

        top.arrays[:] = [None, np.zeros((1, 1, 4), dtype=np.float32)]
        adapter.begin(slot, FakeSource(), 1)
        self.assertTrue(adapter.poll(slot))
        with self.assertRaisesRegex(ValueError, "shape"):
            adapter.read(slot)

        top.arrays[:] = [None, np.zeros((2, 2, 4), dtype=np.float32)]
        adapter.begin(slot, FakeSource(), 2)
        self.assertTrue(adapter.poll(slot))
        self.assertEqual(len(adapter.read(slot)["data"]), 16)


class FakeOutput:
    def __init__(self):
        self.cooks = []
        self.saves = []

    def cook(self, force=False):
        self.cooks.append(force)

    def save(self, path, createFolders=False):
        self.saves.append((path, createFolders))
        return path


class PipelineAndRendererTests(unittest.TestCase):
    def test_pipeline_rebinds_in_place_when_automated_repeat_changes(self):
        pipeline = Pipeline(None, '/unused', time=0)
        pipeline.backend = mock.Mock()

        pipeline.set_time(0.25)
        pipeline.set_time(0.5)

        self.assertEqual([
            mock.call(0.25, pipeline._external_state, delta_time=0.0),
            mock.call(0.5, pipeline._external_state, delta_time=0.25),
        ], pipeline.backend.refresh_uniforms.call_args_list)

    def test_pipeline_configures_and_submits_output_and_render_to_preserves_save(self):
        pipeline = Pipeline.__new__(Pipeline)
        pipeline.width = 4
        pipeline.height = 2
        pipeline.output = FakeOutput()
        pipeline.sink_manager = SinkManager()
        pipeline._time = 0.25
        pipeline._effect_tops = []
        pipeline.backend = mock.Mock()
        pipeline.surfaces = mock.Mock(ops=[])
        sink = RecordingSink()
        pipeline.add_sink(sink)
        pipeline._configure_sinks()
        self.assertFalse(pipeline.should_defer_render())
        self.assertFalse(pipeline.shouldDeferRender())
        defer_sink = DeferringSink(defer=True)
        pipeline.add_sink(defer_sink)
        self.assertTrue(pipeline.should_defer_render())
        self.assertTrue(pipeline.shouldDeferRender())

        self.assertTrue(pipeline.submit_frame(42.25))
        self.assertEqual(sink.submissions, [(pipeline.output, 42.25)])
        self.assertEqual(pipeline.render_to("frame.png"), "frame.png")
        self.assertEqual(len(sink.submissions), 2)
        self.assertEqual(pipeline.output.saves, [("frame.png", True)])

    def test_pipeline_reports_each_isolated_sink_error_to_the_sink_that_threw_it(self):
        with mock.patch("noisemaker.runtime.pipeline.TDBackend"), \
                mock.patch("noisemaker.runtime.pipeline.SurfaceManager"):
            pipeline = Pipeline(None, None)
        configure_error = RuntimeError("configure failed")
        defer_error = RuntimeError("defer probe failed")
        submit_error = RuntimeError("submit failed")
        reported = []
        state = {"failing": False}

        class FailingSink:
            def configure(self, descriptor):
                if state["failing"]:
                    raise configure_error

            def defer_render(self):
                if state["failing"]:
                    raise defer_error
                return False

            def submit(self, texture, timestamp):
                if state["failing"]:
                    raise submit_error
                return True

            def close(self, options=None):
                pass

            def onError(self, error):
                reported.append(("failed", error))

        class SilentSink:
            def configure(self, descriptor):
                if state["failing"]:
                    raise RuntimeError("silent configure failed")

            def submit(self, texture, timestamp):
                if state["failing"]:
                    raise RuntimeError("silent submit failed")
                return True

            def close(self, options=None):
                pass

        class ThrowingReporterSink:
            def __init__(self):
                self.reports = 0

            def configure(self, descriptor):
                if state["failing"]:
                    raise RuntimeError("configure failed again")

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                pass

            def onError(self, error):
                self.reports += 1
                raise RuntimeError("reporter failed")

        class HealthySink:
            def __init__(self):
                self.calls = []

            def configure(self, descriptor):
                self.calls.append(("configure", descriptor["width"], descriptor["height"]))

            def defer_render(self):
                self.calls.append(("deferRender",))
                return False

            def submit(self, texture, timestamp):
                self.calls.append(("submit", timestamp))
                return True

            def close(self, options=None):
                pass

            def onError(self, error):
                reported.append(("healthy", error))

        pipeline.output = FakeOutput()
        failing_sink = FailingSink()
        silent_sink = SilentSink()
        throwing_reporter = ThrowingReporterSink()
        healthy_sink = HealthySink()
        pipeline.add_sink(failing_sink)
        pipeline.add_sink(silent_sink)
        pipeline.add_sink(throwing_reporter)
        pipeline.add_sink(healthy_sink)

        state["failing"] = True
        pipeline._configure_sinks()
        self.assertFalse(pipeline.should_defer_render())
        self.assertTrue(pipeline.submit_frame(7))

        self.assertEqual(reported, [
            ("failed", configure_error),
            ("failed", defer_error),
            ("failed", submit_error),
        ])
        self.assertEqual(throwing_reporter.reports, 1)
        self.assertEqual(healthy_sink.calls, [
            ("configure", 256, 256), ("deferRender",), ("submit", 7),
        ])
        stats = pipeline.sink_manager.stats
        self.assertEqual(stats[failing_sink], {"accepted": 0, "dropped": 0, "failed": 3})
        self.assertEqual(stats[silent_sink], {"accepted": 0, "dropped": 0, "failed": 2})
        self.assertEqual(stats[throwing_reporter], {"accepted": 1, "dropped": 0, "failed": 1})
        self.assertEqual(stats[healthy_sink], {"accepted": 1, "dropped": 0, "failed": 0})

    def test_renderer_delegates_sink_and_frame_export_apis(self):
        renderer = NMRenderer.__new__(NMRenderer)
        renderer.pipeline = None
        self.assertFalse(renderer.should_defer_render())
        self.assertFalse(renderer.shouldDeferRender())
        with self.assertRaisesRegex(RuntimeError, "active pipeline"):
            renderer.add_sink(RecordingSink())
        with self.assertRaisesRegex(RuntimeError, "active pipeline"):
            renderer.create_frame_export_queue(slots=2)

        queue = object()
        pipeline = mock.Mock()
        pipeline.add_sink.return_value = "remove"
        pipeline.create_frame_export_queue.return_value = queue
        pipeline.should_defer_render.return_value = True
        renderer.pipeline = pipeline
        sink = RecordingSink()
        self.assertEqual(renderer.add_sink(sink), "remove")
        self.assertIs(renderer.create_frame_export_queue(slots=2), queue)
        self.assertTrue(renderer.should_defer_render())
        self.assertTrue(renderer.shouldDeferRender())
        pipeline.add_sink.assert_called_once_with(sink)
        pipeline.create_frame_export_queue.assert_called_once_with(slots=2, on_error=None)
        pipeline.should_defer_render.assert_called()

    def test_renderer_persists_and_delegates_external_input_and_time_controls(self):
        renderer = NMRenderer.__new__(NMRenderer)
        renderer.pipeline = mock.Mock()
        renderer._midi_state = None
        renderer._audio_state = None
        renderer.time = 0.25
        midi = object()
        audio = object()
        requirements = {"needsLegacy": True, "needsLegacyRaw": False, "selected": []}
        renderer.pipeline.get_audio_input_requirements.return_value = requirements

        renderer.set_midi_state(midi)
        renderer.set_audio_state(audio)
        renderer.set_time(0.75)

        self.assertIs(renderer._midi_state, midi)
        self.assertIs(renderer._audio_state, audio)
        self.assertEqual(0.75, renderer.time)
        self.assertEqual(requirements, renderer.get_audio_input_requirements())
        renderer.pipeline.set_midi_state.assert_called_once_with(midi)
        renderer.pipeline.set_audio_state.assert_called_once_with(audio)
        renderer.pipeline.set_time.assert_called_once_with(0.75)

    def _swap_renderer(self, accepted_pipeline, accepted_graph):
        renderer = NMRenderer.__new__(NMRenderer)
        renderer.pipeline = accepted_pipeline
        renderer._graph = accepted_graph
        renderer.owner = PresentOwner()
        renderer.shaders_root = "shaders"
        renderer.width = 256
        renderer.height = 256
        renderer.time = 0.25
        renderer._present_top = None
        renderer._midi_state = None
        renderer._audio_state = None
        return renderer

    def test_renderer_build_swaps_only_after_the_candidate_builds(self):
        accepted = mock.Mock()
        candidate = mock.Mock()
        built_output = object()
        candidate.output = built_output
        renderer = self._swap_renderer(accepted, "accepted-graph")
        order = []
        accepted.teardown.side_effect = lambda: order.append("accepted-teardown")
        candidate.build.side_effect = lambda graph: order.append("candidate-build")

        with mock.patch("noisemaker.runtime.td_backend._td", return_value="nullTOP"), \
                mock.patch("noisemaker.runtime.nm_renderer.Pipeline",
                           mock.Mock(return_value=candidate)) as pipeline_cls:
            output = renderer._build("candidate-graph")

        pipeline_cls.assert_called_once()
        self.assertEqual(order, ["candidate-build", "accepted-teardown"])
        self.assertIs(renderer.pipeline, candidate)
        self.assertEqual("candidate-graph", renderer._graph)
        self.assertIs(renderer._present_top, output)
        self.assertIs(output._connector.source, built_output)
        self.assertIs(candidate.output, output)

    def test_renderer_build_refusal_keeps_the_accepted_pipeline_and_reclaims_the_candidate(self):
        accepted = mock.Mock()
        candidate = mock.Mock()
        renderer = self._swap_renderer(accepted, "accepted-graph")
        candidate.build.side_effect = RuntimeError("candidate build failed")

        with mock.patch("noisemaker.runtime.nm_renderer.Pipeline",
                        mock.Mock(return_value=candidate)):
            with self.assertRaises(RuntimeError):
                renderer._build("candidate-graph")

        candidate.teardown.assert_called_once()
        accepted.teardown.assert_not_called()
        self.assertIs(renderer.pipeline, accepted)
        self.assertEqual("accepted-graph", renderer._graph)

    def test_renderer_presents_through_one_stable_null_across_rebuilds(self):
        accepted = mock.Mock()
        candidate1 = mock.Mock()
        candidate2 = mock.Mock()
        built1, built2 = object(), object()
        candidate1.output = built1
        candidate2.output = built2
        renderer = self._swap_renderer(accepted, "accepted-graph")

        with mock.patch("noisemaker.runtime.td_backend._td", return_value="nullTOP"), \
                mock.patch("noisemaker.runtime.nm_renderer.Pipeline",
                           mock.Mock(side_effect=[candidate1, candidate2])):
            first = renderer._build("graph-1")
            second = renderer._build("graph-2")

        self.assertEqual(1, len(renderer.owner.created))
        self.assertIs(first, second)
        self.assertIs(renderer._present_top, first)
        self.assertEqual("nm_present", first.name)
        self.assertIs(first._connector.source, built2)
        self.assertIs(candidate2.output, first)
        self.assertIs(renderer.pipeline, candidate2)
        self.assertEqual(1, accepted.teardown.call_count)

    def test_renderer_build_keeps_the_accepted_pipeline_when_the_rewire_fails(self):
        accepted = mock.Mock()
        candidate = mock.Mock()
        renderer = self._swap_renderer(accepted, "accepted-graph")

        class FailingConnector(PresentConnector):
            def connect(self, source):
                raise RuntimeError("rewire failed")

        class FailingTop(PresentTop):
            def __init__(self, name):
                super().__init__(name)
                self._connector = FailingConnector(self)

        stuck = FailingTop("nm_present")
        renderer._present_top = stuck

        with mock.patch("noisemaker.runtime.td_backend._td", return_value="nullTOP"), \
                mock.patch("noisemaker.runtime.nm_renderer.Pipeline",
                           mock.Mock(return_value=candidate)):
            with self.assertRaises(RuntimeError):
                renderer._build("candidate-graph")

        candidate.teardown.assert_called_once()
        accepted.teardown.assert_not_called()
        self.assertIs(renderer.pipeline, accepted)
        self.assertEqual("accepted-graph", renderer._graph)
        self.assertIsNone(stuck._connector.source)
        self.assertIs(renderer._present_top, stuck)

    def test_renderer_refused_build_leaves_the_accepted_pipeline_unpresented(self):
        accepted = mock.Mock()
        candidate = mock.Mock()
        candidate.build.side_effect = RuntimeError("candidate build failed")
        renderer = self._swap_renderer(accepted, "accepted-graph")

        with mock.patch("noisemaker.runtime.nm_renderer.Pipeline",
                        mock.Mock(return_value=candidate)):
            with self.assertRaises(RuntimeError):
                renderer._build("candidate-graph")

        self.assertEqual([], renderer.owner.created)
        self.assertIsNone(renderer._present_top)
        self.assertIs(renderer.pipeline, accepted)

    def test_sink_manager_add_closes_sink_when_configure_reentrantly_closes_manager(self):
        manager = SinkManager()
        manager.configure({"width": 64, "height": 64})
        closed = []

        class ClosingOnConfigureSink:
            def configure(self, descriptor):
                manager.close()

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                closed.append(options)

        sink = ClosingOnConfigureSink()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            manager.add(sink)

        self.assertEqual(len(closed), 1)
        self.assertEqual(manager._registrations, [])
        self.assertNotIn(sink, manager._registrations_by_sink)
        self.assertEqual(len(manager.stats), 0)

    def test_sink_manager_add_closes_sink_when_configure_closes_manager_then_raises(self):
        reported = []
        manager = SinkManager(on_error=lambda error, sink: reported.append((str(error), sink)))
        manager.configure({"width": 64, "height": 64})
        closed = []

        class CloseThenRaiseSink:
            def configure(self, descriptor):
                manager.close()
                raise RuntimeError("callback failed")

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                closed.append(options)

        sink = CloseThenRaiseSink()
        with self.assertRaisesRegex(RuntimeError, "callback failed"):
            manager.add(sink)

        self.assertTrue(manager._closed)
        self.assertEqual(len(closed), 1)
        self.assertEqual(reported, [])
        self.assertEqual(manager._registrations, [])
        self.assertNotIn(sink, manager._registrations_by_sink)
        self.assertEqual(len(manager._pending_sinks), 0)
        self.assertEqual(len(manager.stats), 0)

        # Also isolate a close() error during cleanup without masking the callback error.
        reported2 = []
        manager2 = SinkManager(on_error=lambda error, sink: reported2.append((str(error), sink)))
        manager2.configure({"width": 64, "height": 64})
        close_attempts = []

        class CloseThenRaiseAndFailCloseSink:
            def configure(self, descriptor):
                manager2.close()
                raise RuntimeError("callback failed")

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                close_attempts.append(options)
                raise RuntimeError("close failed")

        sink2 = CloseThenRaiseAndFailCloseSink()
        with self.assertRaisesRegex(RuntimeError, "callback failed"):
            manager2.add(sink2)

        self.assertTrue(manager2._closed)
        self.assertEqual(len(close_attempts), 1)
        self.assertEqual(reported2, [("close failed", sink2)])
        self.assertEqual(len(manager2._pending_sinks), 0)

    def test_sink_manager_add_rejects_reentrant_duplicate_registration_in_configure(self):
        manager = SinkManager()
        manager.configure({"width": 64, "height": 64})
        submitted = []

        class UnconditionalReentrantAddSink:
            def __init__(self):
                self.configure_calls = 0
                self.closes = 0
                self.reenter = True

            def configure(self, descriptor):
                self.configure_calls += 1
                if self.reenter:
                    manager.add(self)

            def submit(self, texture, timestamp):
                submitted.append((texture, timestamp))
                return True

            def close(self, options=None):
                self.closes += 1

        sink = UnconditionalReentrantAddSink()
        with self.assertRaisesRegex(ValueError, "already registered"):
            manager.add(sink)

        # Rejected immediately on in-flight re-entry without recursing into configure() again.
        self.assertEqual(sink.configure_calls, 1)
        self.assertEqual(manager._registrations, [])
        self.assertNotIn(sink, manager._registrations_by_sink)
        self.assertEqual(len(manager._pending_sinks), 0)
        self.assertEqual(len(manager.stats), 0)

        # Pending guard was cleared on error, so a later non-reentrant add succeeds once.
        sink.reenter = False
        manager.add(sink)
        self.assertEqual(len(manager._registrations), 1)
        manager.remove(sink)
        self.assertEqual(manager._registrations, [])
        self.assertNotIn(sink, manager._registrations_by_sink)
        self.assertEqual(len(manager.stats), 0)
        manager.submit("frame", 1.0)
        self.assertEqual(submitted, [])

        # If configure() catches the re-entrant ValueError, the outer add still registers once.
        caught = []

        class CatchingReentrantAddSink:
            def __init__(self):
                self.configure_calls = 0

            def configure(self, descriptor):
                self.configure_calls += 1
                try:
                    manager.add(self)
                except ValueError as err:
                    caught.append(str(err))

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                pass

        catching_sink = CatchingReentrantAddSink()
        manager.add(catching_sink)
        self.assertEqual(catching_sink.configure_calls, 1)
        self.assertEqual(caught, ["Sink is already registered"])
        self.assertEqual(len(manager._registrations), 1)
        self.assertEqual(len(manager._pending_sinks), 0)
        manager.remove(catching_sink)
        self.assertEqual(manager._registrations, [])


class ReentrancyGuardTests(unittest.TestCase):
    """Re-entrancy guards for FrameExportQueue epochs and SinkManager snapshots."""

    def test_frame_export_configure_reentrant_close_and_reconfigure(self):
        destroyed0 = []
        queue0 = None

        class CloseOnFirstSlotAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                slot = f"slot{index}"
                if index == 0:
                    queue0.close()
                return slot

            def destroy_slot(self, slot):
                destroyed0.append(slot)

        queue0 = FrameExportQueue(CloseOnFirstSlotAdapter(), slots=2)
        queue0.configure({"width": 16})
        self.assertTrue(queue0._closed)
        self.assertFalse(queue0._configured)
        self.assertEqual(destroyed0, ["slot0"])

        destroyed_last = []
        queue_last = None

        class CloseOnLastSlotAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                slot = f"slot{index}"
                if index == 1:
                    queue_last.close()
                return slot

            def destroy_slot(self, slot):
                destroyed_last.append(slot)

        queue_last = FrameExportQueue(CloseOnLastSlotAdapter(), slots=2)
        queue_last.configure({"width": 16})
        self.assertTrue(queue_last._closed)
        self.assertFalse(queue_last._configured)
        self.assertEqual(destroyed_last, ["slot0", "slot1"])

        destroyed_re = []
        queue_re = None
        entered = [False]

        class ReconfigOnCreateAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                slot = f"w{descriptor['width']}_s{index}"
                if not entered[0] and index == 0:
                    entered[0] = True
                    queue_re.configure({"width": 32})
                return slot

            def destroy_slot(self, slot):
                destroyed_re.append(slot)

        queue_re = FrameExportQueue(ReconfigOnCreateAdapter(), slots=2)
        queue_re.configure({"width": 16})
        self.assertTrue(queue_re._configured)
        self.assertEqual([r["adapter_slot"] for r in queue_re._slots], ["w32_s0", "w32_s1"])
        self.assertEqual(destroyed_re, ["w16_s0"])

    def test_frame_export_enqueue_reentrant_close_and_reconfigure(self):
        queue_close = None

        class CloseOnBeginAdapter(FakeAdapter):
            def begin(self, slot, texture, timestamp):
                queue_close.close()

        queue_close = FrameExportQueue(CloseOnBeginAdapter(), slots=2)
        queue_close.configure({"width": 16})
        enq = queue_close.enqueue("tex0", 1.0, lambda *a: None)
        self.assertFalse(enq)
        self.assertTrue(queue_close._closed)
        self.assertEqual(queue_close.stats["accepted"], 0)

        queue_re = None
        reentered = [False]

        class ReconfigThenFailBeginAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                return {"id": f"w{descriptor['width']}_s{index}", "ready": False}

            def begin(self, slot, texture, timestamp):
                if not reentered[0]:
                    reentered[0] = True
                    queue_re.configure({"width": 32})
                    ok = queue_re.enqueue("new_tex", 2.0, lambda *a: None)
                    assert ok is True
                    raise RuntimeError("stale begin failed")
                slot["texture"] = texture

        queue_re = FrameExportQueue(ReconfigThenFailBeginAdapter(), slots=2)
        queue_re.configure({"width": 16})
        enq = queue_re.enqueue("old_tex", 1.0, lambda *a: None)
        self.assertFalse(enq)
        self.assertTrue(queue_re._slots[0]["pending"])
        self.assertEqual(queue_re._slots[0]["texture"], "new_tex")
        self.assertEqual(queue_re.stats, {"accepted": 1, "dropped": 1, "completed": 0, "failed": 0})

    def test_frame_export_poll_stops_immediately_on_reentrant_configure_or_close(self):
        polled = []
        received = []
        queue = None

        class PollReconfigAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                return {"id": f"s{index}_w{descriptor['width']}", "ready": True, "texture": None}

            def begin(self, slot, texture, timestamp):
                slot["texture"] = texture

            def poll(self, slot):
                polled.append(slot["id"])
                return slot["ready"]

            def read(self, slot):
                return f"frame_{slot['id']}"

        queue = FrameExportQueue(PollReconfigAdapter(), slots=2)
        queue.configure({"width": 16})

        def on_old_frame(frame, ts, ctx):
            received.append(("old", frame))
            queue.configure({"width": 32})
            queue.enqueue("new_a", 3.0, lambda f, t, c: received.append(("new1", f)))
            queue.enqueue("new_b", 4.0, lambda f, t, c: received.append(("new2", f)))

        queue.enqueue("old_a", 1.0, on_old_frame)
        queue.enqueue("old_b", 2.0, lambda f, t, c: received.append(("old2", f)))
        queue.poll()

        self.assertEqual(polled, ["s0_w16"])
        self.assertEqual(received, [("old", "frame_s0_w16")])
        self.assertTrue(queue._slots[0]["pending"])
        self.assertTrue(queue._slots[1]["pending"])

        queue.poll()
        self.assertEqual(polled, ["s0_w16", "s0_w32", "s1_w32"])
        self.assertEqual(received, [
            ("old", "frame_s0_w16"),
            ("new1", "frame_s0_w32"),
            ("new2", "frame_s1_w32"),
        ])

    def test_sink_manager_reentrancy_across_submit_configure_and_defer(self):
        m_sub = SinkManager()
        s3 = RecordingSink()

        class AddOnSubmitSink(RecordingSink):
            def submit(self, texture, timestamp):
                m_sub.add(s3)
                return super().submit(texture, timestamp)

        s1 = AddOnSubmitSink()
        s2 = RecordingSink()
        m_sub.add(s1)
        m_sub.add(s2)
        m_sub.submit("f1", 1.0)
        self.assertEqual(len(s1.submissions), 1)
        self.assertEqual(len(s2.submissions), 1)
        self.assertEqual(len(s3.submissions), 1)
        m_sub.submit("f2", 2.0)
        self.assertEqual(len(s3.submissions), 2)

        m_cfg = SinkManager()
        c3 = RecordingSink()

        class AddOnConfigureSink(RecordingSink):
            def configure(self, descriptor):
                super().configure(descriptor)
                m_cfg.add(c3)

        c1 = AddOnConfigureSink()
        c2 = RecordingSink()
        m_cfg.add(c1)
        m_cfg.add(c2)
        m_cfg.configure({"width": 16})
        self.assertEqual(len(c1.configurations), 1)
        self.assertEqual(len(c2.configurations), 1)
        self.assertEqual(len(c3.configurations), 1)

        m_def = SinkManager()
        d_new = DeferringSink(defer=True)

        class AddOnDeferSink:
            def configure(self, descriptor):
                pass

            def submit(self, texture, timestamp):
                return True

            def close(self, options=None):
                pass

            def defer_render(self):
                m_def.add(d_new)
                return False

        m_def.add(AddOnDeferSink())
        self.assertTrue(m_def.should_defer_render())

        m_close = SinkManager()
        after = RecordingSink()

        class CloseOnSubmitSink(RecordingSink):
            def submit(self, texture, timestamp):
                m_close.close()
                return True

        m_close.add(CloseOnSubmitSink())
        m_close.add(after)
        m_close.submit("f", 1.0)
        self.assertEqual(after.submissions, [])


if __name__ == "__main__":
    unittest.main()
