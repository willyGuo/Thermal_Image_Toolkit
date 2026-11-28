"""Save-only ADPHE histogram, inclusive CDF and native/8-bit LUT report."""

import csv

from thermal_toolkit.algorithms.weighted_plateau import weighted_plateau_u8
from thermal_toolkit.algorithms.tone_mapping import tone_mapping_parameters


def save_weighted_plateau_intervals(path, image, input_max, parameters):
    parameters = tone_mapping_parameters("weighted_plateau", parameters, input_max)
    data = {}
    _, info = weighted_plateau_u8(image, input_max, interval_data=data, **parameters)
    with open(path, "w", newline="", encoding="utf-8-sig") as destination:
        writer = csv.writer(destination)
        writer.writerow([
            "dn", "input_count", "plateau_count", "cumulative_count", "cdf",
            "native_output", "output_u8", "upper_plateau_count", "lower_plateau_count",
            "input_levels", "peak_window", "local_peak_count", "peak_fallback", "reference_doi",
        ])
        for dn in range(int(input_max) + 1):
            writer.writerow([
                dn, int(data["histogram"][dn]), float(data["processed_histogram"][dn]),
                float(data["cumulative_histogram"][dn]), float(data["cdf"][dn]),
                int(data["native_lut"][dn]), int(data["lut"][dn]),
                info["upper_plateau_count"], info["lower_plateau_count"], info["input_levels"],
                info["plateau_window"], info["local_peak_count"], info["peak_fallback"],
                info["reference_doi"],
            ])
