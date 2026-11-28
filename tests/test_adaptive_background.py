"""Native-DN adaptive Background: contrast, routing and saved GUI state."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from thermal_toolkit.algorithms.adaptive_tail import adaptive_tail_u8
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline, pipeline_execution_json
from thermal_toolkit.algorithms.soc_large_scale import background_soc_u8
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame

PRESET = dict(background_mode='adaptive_tail', background_target_gray=70.,
              background_protect_extremes=True, large_scale_gain=0.)


def source_frame():
    # Dense, narrow background plus a sparse but structured warm region.
    a=np.tile(np.arange(4540,4572,dtype=np.uint16), (96,4))
    a[50:90,90:125]=np.linspace(4620,4870,1400).reshape(40,35).astype(np.uint16)
    return a


class AdaptiveBackgroundTests(unittest.TestCase):
    def test_sparse_warm_region_retains_grayscale_and_monotonicity(self):
        source=source_frame()
        output,lut,info=adaptive_tail_u8(source)
        self.assertTrue(info['tail_active'])
        self.assertGreater(np.percentile(output[source>info['knee_dn']],90)-
                           np.percentile(output[source>info['knee_dn']],10),100)
        self.assertTrue(np.all(np.diff(lut.astype(int))>=0))
        self.assertLessEqual(int(np.diff(lut.astype(int)).max()),3)
        shifted,_,_=adaptive_tail_u8(source+100)
        np.testing.assert_array_equal(output,shifted)

    def test_constant_isolated_outlier_and_invalid_input(self):
        for val in [0,4500,16383]:
            source=np.full((32,48),val,dtype=np.uint16)
            out,info=background_soc_u8(source,16383,**PRESET)
            self.assertFalse(info['tail_active'])
            self.assertTrue(np.all(out==70))
        source=np.full((64,64),4500,dtype=np.uint16);source[0,0]=16383
        self.assertFalse(adaptive_tail_u8(source)[2]['tail_active'])
        for source in [np.array([1]),np.array([[np.nan]]),np.array([[-1]]),np.array([[1.5]]),np.array([[20000]])]:
            with self.assertRaises(ValueError):adaptive_tail_u8(source)

    def test_native_pipeline_replaces_clipped_tone_mapping_and_uvc_matches(self):
        source=source_frame();clipped=np.full(source.shape,255,dtype=np.uint8)
        stages=[AlgorithmStage('background_soc',parameters=PRESET)]
        expected,_=background_soc_u8(source,16383,**PRESET)
        output,records=apply_algorithm_pipeline(clipped,stages,native_source=source,native_input_max=16383)
        np.testing.assert_array_equal(output,expected)
        self.assertIn('native/source DN 0..16383',records[0]['details'][0])
        self.assertEqual(pipeline_execution_json(records)[0]['parameters']['background_mode'],'adaptive_tail')
        uvc=process_uvc_pipeline_frame(source,dict(stages=stages,raw_max=16383,revision=1))
        self.assertEqual(uvc['pipeline_input_max'],16383)
        self.assertEqual(uvc['records'][0]['input_source'],'native_dn')
        np.testing.assert_array_equal(uvc['pipeline_input'],source)
        np.testing.assert_array_equal(uvc['final_image'],expected)

    def test_rejects_late_stage_and_preserves_8bit_uvc(self):
        with self.assertRaisesRegex(ValueError,'first enabled'):
            apply_algorithm_pipeline(source_frame(),[AlgorithmStage('gamma'),AlgorithmStage('background_soc',parameters=PRESET)],input_max=16383)
        source=(source_frame()%256).astype(np.uint8)
        expected,_=background_soc_u8(source,255,**PRESET)
        result=process_uvc_pipeline_frame(source,dict(stages=[AlgorithmStage('background_soc',parameters=PRESET)],raw_max=16383,revision=2))
        self.assertEqual(result['pipeline_input_max'],255)
        np.testing.assert_array_equal(result['final_image'],expected)

    def test_legacy_and_saved_state(self):
        old=AlgorithmStage('background_soc',parameters=dict(large_scale_gain=2))
        self.assertEqual(old.parameters['background_mode'],'classic')
        self.assertFalse(old.parameters['background_protect_extremes'])
        new=AlgorithmStage('background_soc',parameters=PRESET)
        saved=json.loads(json.dumps(new.to_dict()))
        loaded=AlgorithmStage(saved['algorithm'],saved['enabled'],saved['parameters'])
        self.assertEqual(new.parameters,loaded.parameters)

    def test_image_and_uvc_controls_preview_save_reset(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from PIL import Image
        app=QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit,'refresh_camera_devices'):
            window=ThermalRawToolkit()
        try:
            for editor in (window.raw_pipeline_editor,window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('background_soc')])
                editor.stage_background_mode.setCurrentIndex(editor.stage_background_mode.findData('adaptive_tail'))
                stage=editor.stages()[0]
                self.assertEqual(stage.parameters['background_target_gray'],70)
                self.assertTrue(stage.parameters['background_protect_extremes'])
                self.assertEqual(stage.parameters['large_scale_gain'],0)
                saved=json.loads(json.dumps(editor.configuration()))
                editor.set_stages(saved)
                self.assertEqual(editor.configuration(),saved)
                self.assertEqual(editor.stage_background_mode.currentData(),'adaptive_tail')
                self.assertTrue(editor.stage_background_protect_extremes.isChecked())
            source=source_frame()
            info=dict(value_max=16383,bit_depth=14,value_name='RAW DN',source_type='raw',width=128,height=96)
            window.raw_algorithm_source=source;window.raw_algorithm_info=info
            with patch.object(window,'make_output',side_effect=AssertionError('Preview wrote files')):
                self.assertTrue(window.refresh_raw_pipeline_preview())
            expected,_=background_soc_u8(source,16383,**PRESET)
            np.testing.assert_array_equal(window.raw_pipeline_final,expected)
            self.assertIn('bypassed',window.tone_mapping_calculated.text())
            # RAW right shift must be honored before native adaptive processing.
            window.raw_shift_bits.setValue(1)
            self.assertTrue(window.refresh_raw_pipeline_preview())
            shifted,_=background_soc_u8(source>>1,16383,**PRESET)
            np.testing.assert_array_equal(window.raw_pipeline_final,shifted)
            window.raw_shift_bits.setValue(0)
            module='thermal_toolkit.features.image_algorithm.page.'
            with tempfile.TemporaryDirectory() as folder:
                dest=Path(folder)
                with patch.object(window,'load_analysis_source',return_value=(source,info)),patch.object(window,'make_output',return_value=dest),patch(module+'save_histogram_excel'),patch(module+'save_quality_excel'):
                    window.run_raw_algorithm()
                manifest=json.loads((dest/'pipeline.json').read_text(encoding='utf-8'))
                self.assertFalse(manifest['tone_mapping']['used_by_pipeline'])
                self.assertEqual(manifest['pipeline'][0]['parameters']['background_mode'],'adaptive_tail')
                np.testing.assert_array_equal(np.asarray(Image.open(dest/'final_pipeline.png')),expected)
            for editor in (window.raw_pipeline_editor,window.uvc_pipeline_editor):
                editor.reset_selected_step()
                self.assertEqual(editor.configuration()[0]['parameters'],DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'])
                self.assertEqual(editor.stage_background_mode.currentData(),'classic')
        finally:
            window.close();app.processEvents()


if __name__=='__main__':unittest.main()
