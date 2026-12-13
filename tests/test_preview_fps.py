"""Numerical checks for stable FPS and response to real throughput changes."""

import statistics
import unittest

from thermal_toolkit.uvc.fps import PreviewFpsCounter, UvcPreviewFlowCounter


class PreviewFpsTests(unittest.TestCase):
    def test_startup_uses_frame_intervals_and_waits_half_second(self):
        counter = PreviewFpsCounter()
        self.assertEqual(counter.frame(100.0), 0.0)
        self.assertEqual(counter.frame(100.25), 0.0)
        self.assertEqual(counter.frame(100.5), 4.0)
        self.assertEqual(counter.frame(100.6), 4.0)

    def test_steady_30_and_60_fps_are_not_biased_by_counting_first_frame(self):
        for fps in (30, 60):
            counter = PreviewFpsCounter()
            for i in range(fps * 8 + 1):
                measured = counter.frame(i / fps)
                if i >= fps:
                    self.assertAlmostEqual(measured, fps)

    def test_jitter_is_smaller_than_old_half_second_measurement(self):
        counter = PreviewFpsCounter()
        smooth, original = [], []
        started, count = 0.0, 0
        for i in range(601):
            # Alternating scheduling delays around a constant 30 FPS source.
            now = i / 30 + (0.012 if (i // 15) % 2 else 0.0)
            value = counter.frame(now)
            count += 1
            if now - started >= 0.5:
                if now >= 4.0:
                    original.append(count / (now - started))
                    smooth.append(value)
                started, count = now, 0
        self.assertLess(statistics.pstdev(smooth), statistics.pstdev(original) / 2)

    def test_real_rate_drop_is_fully_reflected_after_window_and_refresh(self):
        counter = PreviewFpsCounter()
        for i in range(181):
            counter.frame(i / 60)
        for i in range(1, 91):
            measured = counter.frame(3.0 + i / 30)
            if i >= 76:
                self.assertAlmostEqual(measured, 30.0)

    def test_gap_is_included_in_next_reading(self):
        counter = PreviewFpsCounter()
        for i in range(121):
            counter.frame(i / 60)
        self.assertLess(counter.frame(4.0), 1.0)

    def test_reset_discards_old_stream_and_counters_are_independent(self):
        first, second = PreviewFpsCounter(), PreviewFpsCounter()
        for i in range(121):
            first.frame(i / 60)
            second.frame(i / 30)
        self.assertAlmostEqual(first.value, 60.0)
        self.assertAlmostEqual(second.value, 30.0)
        first.reset()
        self.assertEqual(first.frame(1000.0), 0.0)
        for i in range(1, 16):
            first.frame(1000.0 + i / 30)
        self.assertAlmostEqual(first.value, 30.0)
        self.assertAlmostEqual(second.value, 30.0)


class UvcPreviewFlowTests(unittest.TestCase):
    def test_sixty_received_fifty_consumed_counts_only_gui_mailbox_skips(self):
        flow, preview = UvcPreviewFlowCounter(), PreviewFpsCounter()
        for sequence in range(1, 602):
            if sequence % 6 == 0:  # Five of every six received frames are consumed.
                continue
            timestamp = (sequence - 1) / 60
            self.assertTrue(flow.frame(sequence, timestamp))
            preview.frame(timestamp)
        self.assertAlmostEqual(flow.received_fps, 60.0)
        self.assertAlmostEqual(preview.value, 50.0, delta=0.5)
        self.assertAlmostEqual(flow.window_seconds, 2.0)
        self.assertEqual(flow.gui_skipped_frames, 20)
        self.assertAlmostEqual(flow.gui_skipped_fps, 10.0)

    def test_weighted_interval_uses_matching_sequence_and_skip_boundaries(self):
        flow = UvcPreviewFlowCounter()
        for sequence, timestamp in ((1, 0.0), (2, 0.01), (20, 1.0), (31, 2.0), (61, 3.0)):
            flow.frame(sequence, timestamp)
        self.assertAlmostEqual(flow.window_seconds, 2.0)
        self.assertAlmostEqual(flow.received_fps, 20.5)
        self.assertEqual(flow.gui_skipped_frames, 39)
        self.assertAlmostEqual(flow.gui_skipped_fps, 19.5)

    def test_consecutive_sequences_with_slow_reception_are_not_gui_skips(self):
        flow = UvcPreviewFlowCounter()
        for sequence in range(1, 122):
            flow.frame(sequence, (sequence - 1) / 30)
        self.assertAlmostEqual(flow.received_fps, 30.0)
        self.assertEqual(flow.gui_skipped_frames, 0)
        self.assertEqual(flow.gui_skipped_fps, 0.0)

    def test_old_skips_leave_the_rolling_window(self):
        flow = UvcPreviewFlowCounter()
        flow.frame(1, 0.0)
        flow.frame(4, 0.05)
        self.assertEqual(flow.gui_skipped_frames, 2)
        for sequence in range(5, 186):
            flow.frame(sequence, (sequence - 1) / 60)
        self.assertGreaterEqual(flow.window_seconds, 2.0)
        self.assertLess(flow.window_seconds, 2.02)
        self.assertEqual(flow.gui_skipped_frames, 0)
        self.assertAlmostEqual(flow.received_fps, 60.0)

    def test_invalid_samples_do_not_change_baseline_or_counts_and_reset_starts_fresh(self):
        flow = UvcPreviewFlowCounter()
        flow.frame(1, 0.0)
        flow.frame(3, 0.5)
        expected = (flow.received_fps, flow.gui_skipped_frames, flow.window_seconds)
        invalid = ((3, 0.6), (2, 0.6), (4, 0.5), (4, 0.4), (4, float('nan')),
                   (4, float('inf')), (4, None), (4, 'bad'), (0, 1.0),
                   (-1, 1.0), (3.5, 1.0), ('4', 1.0), (True, 1.0))
        for sequence, timestamp in invalid:
            with self.subTest(sequence=sequence, timestamp=timestamp):
                self.assertFalse(flow.frame(sequence, timestamp))
                self.assertEqual((flow.received_fps, flow.gui_skipped_frames, flow.window_seconds), expected)
        self.assertTrue(flow.frame(4, 1.0))
        self.assertEqual(flow.received_fps, 3.0)
        self.assertEqual(flow.gui_skipped_frames, 1)
        flow.reset()
        self.assertEqual(flow.gui_skipped_frames, 0)
        self.assertEqual(flow.window_seconds, 0.0)
        self.assertTrue(flow.frame(1, 1000.0))
        self.assertEqual(flow.received_fps, 0.0)
        flow.frame(2, 1000.5)
        self.assertEqual(flow.received_fps, 2.0)
        self.assertEqual(flow.gui_skipped_frames, 0)


if __name__ == '__main__':
    unittest.main()
