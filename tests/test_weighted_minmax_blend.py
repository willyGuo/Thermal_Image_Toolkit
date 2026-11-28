"""Explicit scene-Min/Max blend, ACI precedence, gain, grid, exports and UI."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.weighted_grid import histogram_weighted_grid_u8
from thermal_toolkit.algorithms.parameters import (
    AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS, default_algorithm_parameters,
)
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


class MinMaxBlendTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        weighted_aci.configure_weighted_aci({'enabled': False})
        self.source = np.repeat([100, 104, 110], [10, 2, 1]).reshape(1,-1)

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.old)

    def test_hand_computed_weighted_linear_and_mixed_values(self):
        # Adjacent interval weights sum to 15. At DN104 the cumulative
        # weighted allocation is 12/15*255=204, while Min/Max linear is 102.
        for percent, expected in ((0,[0,204,255]),(30,[0,173,255]),(50,[0,153,255]),(100,[0,102,255])):
            data={}
            result,info=histogram_weighted_mapping_native_u8(self.source,16383,clip_limit=0,
                linear_blend=True,linear_percent=percent,interval_data=data)
            self.assertEqual([int(result[self.source==dn][0]) for dn in (100,104,110)],expected)
            self.assertEqual(info['linear_min_dn'],100)
            self.assertEqual(info['linear_max_dn'],110)
            self.assertEqual(info['linear_gain_gray_per_dn'],25.5)
            self.assertEqual(data['scene_linear_lut'][104],102)
            self.assertEqual(info['processing_order'][-2:],["scene_minmax_linear_blend","gain_limit"])

    def test_disabled_blend_preserves_manual_and_automatic_results(self):
        for automatic in (False,True):
            weighted_aci.configure_weighted_aci({'enabled':automatic})
            expected,_=histogram_weighted_mapping_native_u8(self.source,16383,gain_limit=.2)
            for percent in (0,30,100):
                result,info=histogram_weighted_mapping_native_u8(self.source,16383,gain_limit=.2,
                    linear_blend=False,linear_percent=percent)
                np.testing.assert_array_equal(result,expected)
                self.assertFalse(info['linear_blend_enabled'])

    def test_explicit_blend_replaces_automatic_mix_but_retains_clip(self):
        weighted_aci.configure_weighted_aci({'enabled':True,'parameter_mode':'single',
                                           'relative_range_thl':1,'relative_range_thh':2})
        actual={}
        _,info=histogram_weighted_mapping_native_u8(self.source,16383,linear_blend=True,
            linear_percent=30,lut_data=actual)
        self.assertEqual(info['aci_ratio'],0)
        cap=info['clip_count_per_bin']
        weighted_aci.configure_weighted_aci({'enabled':False})
        pure={}
        histogram_weighted_mapping_native_u8(self.source,16383,
            clip_limit=cap*3/self.source.size,lut_data=pure)
        linear=np.clip((np.arange(16384)-100)*25.5,0,255)
        expected=np.rint(.3*linear+.7*pure['lut']).astype(np.uint8)
        np.testing.assert_array_equal(actual['lut'],expected)
        self.assertNotIn('aci_mapping_blend',info)
        self.assertIn('replaced',weighted_aci.describe_weighted_aci(info))

    def test_gain_limit_is_applied_to_mixed_lut_and_preserves_anchor(self):
        before,limited={},{}
        histogram_weighted_mapping_native_u8(self.source,255,clip_limit=0,
            linear_blend=True,linear_percent=30,interval_data=before)
        _,info=histogram_weighted_mapping_native_u8(self.source,255,clip_limit=0,
            linear_blend=True,linear_percent=30,gain_limit=.2,interval_data=limited)
        np.testing.assert_array_equal(limited['before_gain_lut'],before['final_lut'])
        self.assertLessEqual(float(np.diff(limited['limited_lut_float']).max()),.2000001)
        self.assertEqual(limited['final_lut'][info['gain_anchor_dn']],before['final_lut'][info['gain_anchor_dn']])

    def test_full_linear_grid_uses_global_range_even_on_constant_tiles(self):
        source=np.block([[np.full((7,8),100),np.full((7,8),140)],
                         [np.full((7,8),200),np.full((7,8),300)]])
        for grid in (1,2,3):
            result,info=histogram_weighted_grid_u8(source,16383,grid=grid,
                linear_blend=True,linear_percent=100,gain_limit=0)
            np.testing.assert_array_equal(result,np.rint((source-100)*255/200).astype(np.uint8))
            self.assertEqual((info['linear_min_dn'],info['linear_max_dn']),(100,300))
            for tile in info.get('tiles',[]):
                self.assertEqual((tile['linear_min_dn'],tile['linear_max_dn']),(100,300))

    def test_constant_and_empty_inputs(self):
        source=np.full((7,9),8000)
        result,_=histogram_weighted_mapping_native_u8(source,16383)
        self.assertTrue(np.all(result==0))
        for grid in (1,2):
            result,_=histogram_weighted_grid_u8(source,16383,grid=grid,
                linear_blend=True,linear_percent=100)
            self.assertTrue(np.all(result==128))
        result,_=histogram_weighted_mapping_native_u8(np.empty((0,0)),255,linear_blend=True)
        self.assertEqual(result.size,0)

    def test_invalid_percent_and_range(self):
        for percent in (-1,101,float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                histogram_weighted_mapping_native_u8(self.source,16383,linear_blend=True,linear_percent=percent)
        with self.assertRaises(ValueError):
            histogram_weighted_mapping_native_u8(self.source,255,linear_blend=True,linear_range=(110,100))

    def test_csv_global_and_tile_luts_match_preview(self):
        source=np.resize(self.source,(8,26))
        for grid in (1,2):
            params=dict(DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'],
                histogram_weighted_grid=grid,histogram_weighted_linear_blend=True,
                histogram_weighted_linear_percent=30,histogram_weighted_gain_limit=.2)
            result,_,info,_=apply_tone_mapping(source,'histogram_weighted',255,params)
            with tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'intervals.csv'
                save_histogram_weighted_intervals(path,source,255,params)
                with path.open(encoding='utf-8-sig',newline='') as stream:
                    rows=list(csv.DictReader(stream))
            self.assertEqual(len(rows),255*grid*grid)
            for row in rows:
                self.assertEqual(row['linear_blend_enabled'],'True')
                self.assertEqual(float(row['linear_percent']),30)
                self.assertEqual((int(row['linear_min_dn']),int(row['linear_max_dn'])),(100,110))
            if grid==1:
                for dn in np.unique(source):
                    self.assertEqual(int(rows[dn]['final_output_start']),int(result[source==dn][0]))
            else:
                # Every tile's exported before-gain values follow the saved mixture.
                for row in rows:
                    weighted=float(row['weighted_output_start']); linear=float(row['linear_output_start'])
                    self.assertEqual(int(row['before_gain_output_start']),int(np.rint(.3*linear+.7*weighted)))

    def test_enhancement_and_uvc_propagate_enabled_parameters(self):
        source=np.resize(self.source,(12,26)).astype(np.uint8)
        params=dict(default_algorithm_parameters('histogram_weighted'),
                    histogram_weighted_linear_blend=True,histogram_weighted_linear_percent=40,
                    histogram_weighted_gain_limit=0)
        expected,*_=apply_tone_mapping(source,'histogram_weighted',255,params)
        stage=AlgorithmStage('histogram_weighted',parameters=params)
        actual,records=apply_algorithm_pipeline(source,[stage])
        np.testing.assert_array_equal(actual,expected)
        self.assertEqual(records[0]['parameters'],params)
        payload=process_uvc_pipeline_frame(source,{'stages':[stage],'revision':1})
        np.testing.assert_array_equal(payload['final_image'],expected)


class MinMaxBlendUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from thermal_toolkit.core.qt import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_controls_reset_preview_save_and_pipeline_roundtrip(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        old=dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        with patch.object(ThermalRawToolkit,'refresh_camera_devices'):
            window=ThermalRawToolkit()
        try:
            weighted_aci.configure_weighted_aci({'enabled':False})
            combo=window.raw_input_mapping_combo
            combo.setCurrentIndex(combo.findData('histogram_weighted'))
            self.assertFalse(window.tone_histogram_weighted_linear_blend.isChecked())
            self.assertFalse(window.tone_mapping_parameter_rows['histogram_weighted_linear_percent'].isEnabled())
            window.tone_histogram_weighted_linear_blend.setChecked(True)
            self.assertTrue(window.tone_mapping_parameter_rows['histogram_weighted_linear_percent'].isEnabled())
            window.tone_histogram_weighted_linear_percent.setValue(40)
            self.assertFalse(window.tone_histogram_weighted_linear_percent.keyboardTracking())
            combo.setCurrentIndex(combo.findData('linear'))
            combo.setCurrentIndex(combo.findData('histogram_weighted'))
            self.assertEqual(window.current_tone_mapping_parameters()['histogram_weighted_linear_percent'],40)
            source=np.resize(np.arange(8000,8080,dtype=np.uint16),(20,80))
            original=source.copy()
            info=dict(width=80,height=20,bit_depth=14,value_max=16383,value_name='RAW DN',source_type='raw')
            window.raw_algorithm_info=info
            window.raw_algorithm_source=source
            window.raw_shift_bits.setValue(1)
            params=window.current_tone_mapping_parameters()
            with patch.object(window,'make_output',side_effect=AssertionError('Preview wrote output')):
                preview,_,_=window.prepare_raw_pipeline_input(source)
            expected,*_=apply_tone_mapping(source>>1,'histogram_weighted',16383,params)
            np.testing.assert_array_equal(preview,expected)
            self.assertEqual(window.raw_tone_mapping_calculated['linear_min_dn'],4000)
            self.assertEqual(window.raw_tone_mapping_calculated['linear_max_dn'],4039)
            self.assertEqual(window.raw_tone_mapping_calculated['output_min'],int(preview.min()))
            with tempfile.TemporaryDirectory() as folder:
                destination=Path(folder)
                module='thermal_toolkit.features.image_algorithm.page.'
                with patch.object(window,'load_analysis_source',return_value=(source,info)),patch.object(window,'make_output',return_value=destination),patch(module+'save_histogram_excel'),patch(module+'save_quality_excel'):
                    window.run_raw_algorithm()
                saved=json.loads((destination/'pipeline.json').read_text(encoding='utf-8'))
                self.assertEqual(saved['tone_mapping']['parameters'],params)
                self.assertTrue(saved['tone_mapping']['calculated']['linear_blend_enabled'])
                np.testing.assert_array_equal(np.asarray(Image.open(destination/'tone_mapped_histogram_weighted.png')),preview)
                with (destination/'histogram_weighted_intervals.csv').open(encoding='utf-8-sig',newline='') as stream:
                    row=next(csv.DictReader(stream))
                self.assertEqual(row['linear_blend_enabled'],'True')
                self.assertEqual(row['linear_min_dn'],'4000')
            np.testing.assert_array_equal(source,original)
            for editor in (window.raw_pipeline_editor,window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('histogram_weighted')])
                self.assertFalse(editor.stage_histogram_weighted_linear_percent.isEnabled())
                editor.stage_histogram_weighted_linear_blend.setChecked(True)
                self.assertTrue(editor.stage_histogram_weighted_linear_percent.isEnabled())
                editor.stage_histogram_weighted_linear_percent.setValue(40)
                config=json.loads(json.dumps(editor.configuration()))
                editor.set_stages([AlgorithmStage('histogram_weighted',parameters=config[0]['parameters'])])
                self.assertEqual(editor.configuration()[0]['parameters']['histogram_weighted_linear_percent'],40)
                editor.reset_selected_step()
                self.assertFalse(editor.stage_histogram_weighted_linear_blend.isChecked())
                self.assertEqual(editor.stage_histogram_weighted_linear_percent.value(),30)
            window.reset_tone_mapping_parameters()
            self.assertFalse(window.tone_histogram_weighted_linear_blend.isChecked())
            self.assertEqual(window.tone_histogram_weighted_linear_percent.value(),30)
            self.assertFalse(window.tone_mapping_parameter_rows['histogram_weighted_linear_percent'].isEnabled())
        finally:
            window.close()
            self.app.processEvents()
            weighted_aci.configure_weighted_aci(old)


if __name__=='__main__':
    unittest.main()
