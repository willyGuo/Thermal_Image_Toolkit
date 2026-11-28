"""Weighted single-scale option: legacy Off, global-only and spatial export."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.weighted_single_scale import brightness_curve_gray
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


def source_frame():
    y,x=np.mgrid[:33,:47]
    return (9800+5*x+2*y+20*np.sin(x/4)).astype(np.uint16)


class WeightedSingleScaleTests(unittest.TestCase):
    def test_off_keeps_legacy_core_exact(self):
        raw=source_frame()
        actual,*_=apply_tone_mapping(raw,'histogram_weighted',16383,{'histogram_weighted_gain_limit':0})
        expected,_=histogram_weighted_mapping_native_u8(raw,16383,clip_limit=2,
            redistribute=True,bright_weight=1,bright_percentile=70,gain_limit=0)
        np.testing.assert_array_equal(actual,expected)

    def test_brightness_only_has_no_filter_and_respects_existing_parameters(self):
        raw=source_frame()
        params=dict(histogram_weighted_simple_mode='brightness',histogram_weighted_grid=3,
                    histogram_weighted_gain_limit=0,histogram_weighted_bright_weight=2)
        stages={}
        with patch('thermal_toolkit.algorithms.weighted_single_scale._guided_self',
                   side_effect=AssertionError('Brightness Only must not filter')):
            actual,_,info,_=apply_tone_mapping(raw,'histogram_weighted',16383,params,stage_data=stages)
        expected,_=histogram_weighted_mapping_native_u8(raw,16383,clip_limit=2,
            redistribute=True,bright_weight=2,bright_percentile=70,gain_limit=0)
        np.testing.assert_array_equal(stages['weighted_global'],expected)
        np.testing.assert_array_equal(actual,np.floor(brightness_curve_gray(expected)+.5).astype(np.uint8))
        self.assertEqual(info['grid'],1)
        self.assertEqual(info['requested_grid'],3)
        self.assertEqual(info['simple_gain_gray_per_dn'],0)
        np.testing.assert_array_equal(actual,stages['final'])

    def test_modes_domains_and_invalid_combination(self):
        for maximum in [255,16383,65535]:
            for shape in [(1,1),(3,7),(33,47)]:
                raw=np.full(shape,maximum//2,np.uint16)
                for mode in ['brightness','mild','strong']:
                    result,_,info,_=apply_tone_mapping(raw,'histogram_weighted',maximum,
                        {'histogram_weighted_simple_mode':mode})
                    self.assertEqual(result.shape,shape)
                    self.assertEqual(result.dtype,np.uint8)
                    self.assertTrue(np.isfinite(result).all())
                    self.assertGreaterEqual(int(result.min()),3)
                    self.assertLessEqual(int(result.max()),246)
        for params in [dict(histogram_weighted_simple_mode='invalid'),
                       dict(histogram_weighted_simple_mode='mild',histogram_weighted_balanced_background=True)]:
            with self.assertRaises(ValueError):apply_tone_mapping(source_frame(),'histogram_weighted',16383,params)

    def test_pipeline_and_uvc_use_preceding_u8_domain(self):
        original=np.random.default_rng(17).integers(30,220,(33,47),dtype=np.uint8)
        params=dict(histogram_weighted_simple_mode='strong',histogram_weighted_gain_limit=0)
        gamma=AlgorithmStage('gamma',parameters={'gamma':1.2})
        first,_=apply_algorithm_pipeline(original,[gamma])
        expected,*_=apply_tone_mapping(first,'histogram_weighted',255,params)
        stages=[gamma,AlgorithmStage('histogram_weighted',parameters=params)]
        actual,records=apply_algorithm_pipeline(original,stages)
        np.testing.assert_array_equal(actual,expected)
        self.assertEqual(records[-1]['parameters']['histogram_weighted_simple_mode'],'strong')
        uvc=process_uvc_pipeline_frame(original,{'stages':stages,'raw_max':255,'revision':1})
        np.testing.assert_array_equal(uvc['final_image'],expected)

    def test_interval_csv_marks_pre_spatial_lut_and_global_scope(self):
        source=np.random.default_rng(9).integers(20,210,(33,47),dtype=np.uint8)
        params=dict(DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'],
            histogram_weighted_simple_mode='mild',histogram_weighted_grid=4,histogram_weighted_gain_limit=0)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'intervals.csv'
            save_histogram_weighted_intervals(path,source,255,params)
            with path.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
        self.assertEqual(len(rows),255)
        self.assertNotIn('tile_x',rows[0])
        self.assertEqual(rows[0]['simple_mode'],'mild')
        self.assertEqual(rows[0]['lut_columns_scope'],'weighted_before_brightness_and_local_contrast')
        self.assertEqual(rows[0]['spatial_correction_included'],'False')


class WeightedSingleScaleUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from thermal_toolkit.core.qt import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_tone_preview_save_reset_and_pipeline_editor(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from thermal_toolkit.ui.pipeline_editor import AlgorithmPipelineEditor
        with patch.object(ThermalRawToolkit,'refresh_camera_devices'):window=ThermalRawToolkit()
        try:
            self.assertEqual(window.raw_input_mapping_combo.currentData(),'histogram_weighted')
            control=window.tone_histogram_weighted_simple_mode
            self.assertEqual(control.currentData(),'off')
            control.setCurrentIndex(control.findData('mild'))
            self.assertFalse(window.tone_histogram_weighted_grid.isEnabled())
            self.assertFalse(window.tone_histogram_weighted_balanced_background.isEnabled())
            window.tone_histogram_weighted_gain_limit.setValue(0)
            raw=source_frame();original=raw.copy()
            info=dict(bit_depth=14,value_max=16383,value_name='RAW DN',source_type='raw',width=47,height=33)
            window.raw_algorithm_info=info;window.raw_algorithm_source=raw
            window.raw_pipeline_editor.set_stages([])
            params=window.current_tone_mapping_parameters()
            expected,*_=apply_tone_mapping(raw,'histogram_weighted',16383,params)
            with patch.object(window,'make_output',side_effect=AssertionError('Preview wrote output')):
                self.assertTrue(window.refresh_raw_pipeline_preview())
            np.testing.assert_array_equal(window.raw_pipeline_final,expected)
            np.testing.assert_array_equal(raw,original)
            self.assertIn('BEFORE brightness/local correction',window.tone_mapping_calculated.text())
            with tempfile.TemporaryDirectory() as directory:
                output=Path(directory);module='thermal_toolkit.features.image_algorithm.page.'
                with patch.object(window,'load_analysis_source',return_value=(raw,info)), \
                     patch.object(window,'make_output',return_value=output), \
                     patch(module+'save_histogram_excel'),patch(module+'save_quality_excel'):
                    window.run_raw_algorithm()
                manifest=json.loads((output/'pipeline.json').read_text(encoding='utf-8'))
                tone=manifest['tone_mapping']
                self.assertEqual(tone['parameters'],params)
                self.assertEqual(tone['interval_ratios_domain'],'weighted_before_brightness_and_local_contrast')
                self.assertEqual(set(tone['components']),{'weighted_global','brightness_curve','final'})
                np.testing.assert_array_equal(np.array(Image.open(output/tone['output_file'])),expected)
                np.testing.assert_array_equal(np.array(Image.open(output/'final_pipeline.png')),expected)
            window.reset_tone_mapping_parameters()
            self.assertEqual(window.current_tone_mapping_parameters(),DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'])
            self.assertTrue(window.tone_histogram_weighted_grid.isEnabled())
            editor=AlgorithmPipelineEditor()
            try:
                editor.set_stages([AlgorithmStage('histogram_weighted')])
                c=editor.stage_histogram_weighted_simple_mode
                c.setCurrentIndex(c.findData('strong'))
                self.assertEqual(editor.configuration()[0]['parameters']['histogram_weighted_simple_mode'],'strong')
                self.assertFalse(editor.stage_histogram_weighted_grid.isEnabled())
                saved=json.loads(json.dumps(editor.configuration()))
                editor.set_stages(saved)
                self.assertEqual(c.currentData(),'strong')
                editor.reset_selected_step()
                self.assertEqual(c.currentData(),'off')
            finally:editor.close()
        finally:
            window.close();self.app.processEvents()


if __name__=='__main__':unittest.main()
