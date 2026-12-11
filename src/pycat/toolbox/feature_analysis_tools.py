"""
Image Feature Analysis Module for PyCAT

This module provides functions for analyzing image features, including texture, intensity, and shape properties. 
It supports the calculation of Gray Level Co-occurrence Matrix (GLCM) features, image entropy, kurtosis, and Local
Binary Pattern (LBP) features. These functions provide insights into the texture and statistical properties of images
and segmented regions, enabling detailed analysis and comparison of image data.

This is also the module where the cell and puncta analysis functions are located. These functions are designed to
analyze segmented cells and puncta within cells, calculating various properties and statistics to provide insights
into cell and sub-cellular object characteristics. The functions integrate image processing, segmentation, and feature
calculation to facilitate comprehensive analysis of biological images. The results are stored in a data repository
for further analysis and visualization. 

Author
------
    Christian Neureuter, GitHub: https://github.com/cneureuter

Date
----
    4-20-2024
"""

# Third party imports
import os
import numpy as np

from pycat.utils.entity_ref import attach_layer_id, finalize_entity_table, source_path_of
from pycat.utils.object_ref import normalise_bbox_columns
import pandas as pd
import skimage as sk
import scipy.stats as stats
# Via the shim: keeps the measurement functions importable without napari.
from pycat.utils.notify import show_warning as napari_show_warning

# Local application imports
from pycat.toolbox.label_and_mask_tools import binary_morph_operation, opencv_contour_func
from pycat.utils.general_utils import dtype_conversion_func, crop_bounding_box, create_overlay_image, debug_log
from pycat.utils.math_utils import remove_outliers_iqr
# ui_utils pulls in the Qt/napari stack; imported at CALL time so the measurement
# functions in this module (cell_analysis_func, puncta_analysis_func) stay testable
# headlessly.
from pycat.toolbox.image_processing_tools import apply_rescale_intensity
from pycat.toolbox.fast_glcm import glcm_properties
from pycat.kernel import OperationService




# Image feature functions 

def _um2_per_px(data_repository):
    """um^2 per pixel through the one pixel-size gate (Completion Spec A5). The loader's 1-um/px placeholder is
    not a calibration: the gate falls back to it ON THE RECORD (areas then in px^2), never silently."""
    from pycat.utils.pixel_size import pixel_size_um_or_default
    return pixel_size_um_or_default(data_repository, context='cell / puncta areas') ** 2


def _masked_graycomatrix(image_8bit, mask, distances, angles, levels=256):
    """A gray-level co-occurrence matrix restricted to pairs where BOTH pixels are inside ``mask`` (N6-3 fix).

    ``skimage.feature.graycomatrix`` has no mask parameter, so texture used to be computed over the ROI BOUNDING
    BOX — pulling background pixels and the object/background edge into the matrix, so a uniform object reported a
    large contrast that was entirely edge. This counts only object–object co-occurrences. It is byte-identical to
    ``graycomatrix(..., symmetric=True, normed=True)`` when ``mask`` is all-True (pinned in the tests), so the
    un-masked path is unchanged and only non-rectangular objects change — correctly. Vectorised (one ``bincount``
    per distance/angle), so it stays fast on real objects."""
    H, W = image_8bit.shape
    img = image_8bit.astype(np.int64)
    glcm = np.zeros((levels, levels, len(distances), len(angles)), dtype=np.float64)
    for di, d in enumerate(distances):
        for ai, theta in enumerate(angles):
            dr = int(round(np.sin(theta) * d))
            dc = int(round(np.cos(theta) * d))
            # Reference region where both the pixel and its (dr, dc) partner stay in bounds. An offset larger
            # than the crop leaves an empty region → 0 counts (exactly what skimage does at the border).
            r_lo, r_hi = max(0, -dr), min(H, H - dr)
            c_lo, c_hi = max(0, -dc), min(W, W - dc)
            if r_hi <= r_lo or c_hi <= c_lo:
                continue
            ref = (slice(r_lo, r_hi), slice(c_lo, c_hi))
            par = (slice(r_lo + dr, r_hi + dr), slice(c_lo + dc, c_hi + dc))
            pair = mask[ref] & mask[par]                           # both pixels inside the object
            a, b = img[ref][pair], img[par][pair]
            if a.size:
                counts = np.bincount(a * levels + b, minlength=levels * levels).reshape(levels, levels)
                glcm[:, :, di, ai] = counts
    glcm = glcm + glcm.transpose(1, 0, 2, 3)                        # symmetric, like skimage
    totals = glcm.sum(axis=(0, 1), keepdims=True)
    totals[totals == 0] = 1
    return glcm / totals                                           # normed, like skimage


def calculate_glcm_features(image, object_size, roi_mask=None, min_object_size=3):
    """
    Calculates Gray Level Co-occurrence Matrix (GLCM) features for an image using specified object size parameters
    and an optional region of interest (ROI) mask.

    This function processes the image to extract texture features based on GLCM. It supports customization of the 
    analysis area through an ROI mask and adjusts the calculation detail level using object size specifications.

    Parameters
    ----------
    image : numpy.ndarray
        The input image for which to calculate GLCM features. Expected to be in a compatible format.
    object_size : int
        Defines the scale of the object in the image to determine the calculation granularity.
    roi_mask : numpy.ndarray, optional
        A binary mask that specifies the region of interest within the image. If None, the entire image is analyzed.
    min_object_size : int, optional
        The minimum size for objects when calculating distances in GLCM, defaults to 3.

    Returns
    -------
    features_df : pandas.DataFrame
        A DataFrame containing the calculated GLCM features for each combination of distance and angle.

    Notes
    -----
    The function performs several preprocessing steps on the image, including rescaling and conversion to 8-bit.
    It computes GLCM over a range of distances and angles based on the specified object size and extracts features 
    such as contrast, dissimilarity, homogeneity, ASM, energy, and correlation from the GLCM. The results are averaged 
    over all angles and distances and returned in a DataFrame for easy analysis.
    """
    
    # Handle ROI mask; create a full mask if none is provided
    roi_mask = np.ones(image.shape).astype(bool) if roi_mask is None else roi_mask.astype(bool)

    # Rescale the image and convert to 8-bit for compatibility with GLCM calculations
    img = dtype_conversion_func(image, output_bit_depth='float32')
    scaled_img = apply_rescale_intensity(img)
    image_8bit = dtype_conversion_func(scaled_img, output_bit_depth='uint8')

    # Crop to the ROI bounding box, keeping the mask so the co-occurrence can be restricted to the OBJECT (N6-3).
    cropped_image, cropped_mask, _ = crop_bounding_box(image_8bit, roi_mask)

    # Setup distances and angles for GLCM calculations
    max_object_size = 2 * object_size + 1
    distances = np.arange(min_object_size, max_object_size + 1)
    angles = np.array([0, np.pi/8, np.pi/4, 3*np.pi/8, np.pi/2, 5*np.pi/8, 3*np.pi/4, 7*np.pi/8])

    # Compute GLCM over OBJECT–OBJECT pixel pairs only (not the bounding box, whose background + object/background
    # edge otherwise contaminate the texture — a uniform object used to report a large, spurious contrast).
    glcm = _masked_graycomatrix(cropped_image, cropped_mask, distances, angles)
    properties = ['contrast', 'dissimilarity', 'homogeneity', 'ASM', 'energy', 'correlation']
    glcm_props = glcm_properties(glcm)      # skimage's graycoprops for all six at once, same floats (fast_glcm)
    features_values = {prop: glcm_props[prop].mean(axis=(0, 1)) for prop in properties}

    # Convert features to DataFrame
    features_df = pd.DataFrame([features_values])

    return features_df


def calculate_image_entropy(image, ball_radius, roi_mask=None):
    """
    Calculates the entropy of an image using a local neighborhood defined by a specified ball radius, and optionally,
    within a region of interest (ROI). This function processes the image at multiple bit-depths to derive entropy
    measures that reflect the complexity and texture variations across the image.

    Parameters
    ----------
    image : numpy.ndarray
        The input image on which entropy calculations are to be performed. Expected to be in a compatible format.
    ball_radius : int
        The radius of the structuring element (ball) used to calculate local entropy within the image.
    roi_mask : numpy.ndarray, optional
        A binary mask that defines the region of interest within the image. If None, the entire image is considered.

    Returns
    -------
    entropy_df : pandas.DataFrame
        A DataFrame containing the calculated entropy values for the image at different bit-depths and local entropy
        averaged over the specified ROI.

    Notes
    -----
    The entropy calculation includes:
    - Conversion of the image to 8-bit and 32-bit formats for entropy analysis.
    - Calculation of global entropy for both 8-bit and 32-bit images to assess overall randomness.
    - Calculation of mean local entropy using a ball structuring element, which highlights local variations in image texture.
    The results are presented in a DataFrame, facilitating easy comparison and further analysis.
    """

    # Handle ROI mask; create a full mask if none is provided
    roi_mask = np.ones(image.shape).astype(bool) if roi_mask is None else roi_mask.astype(bool)

    # Rescale the image and convert to 8-bit for compatibility with entropy calculations
    img = dtype_conversion_func(image, output_bit_depth='float32')
    scaled_img = apply_rescale_intensity(img)
    image_8bit = dtype_conversion_func(scaled_img, output_bit_depth='uint8')

    # Entropy over the pixels INSIDE the mask only (A3', Completion Spec). It used to run over the whole bounding-box
    # crop with the outside zeroed, so the zeros became spurious mass in one bin and the "texture" tracked the bbox
    # FILL fraction: for an identical within-mask intensity multiset, 8_bit_entropy fell 81.5 % from a circle (fill
    # 0.79) to a 16:1 ellipse (fill 0.10) -- an eccentricity proxy labelled as texture. Masked, it moves 1.8 %.
    _, cropped_mask, cropped_img = crop_bounding_box(img, roi_mask)
    bit32_entropy = sk.measure.shannon_entropy(cropped_img[cropped_mask])
    masked_image_8bit, _, cropped_img_8bit = crop_bounding_box(image_8bit, roi_mask)
    bit8_entropy = sk.measure.shannon_entropy(cropped_img_8bit[cropped_mask])

    # Calculate mean local rank entropy with specified ball radius
    footprint = sk.morphology.disk(ball_radius)
    bit8_rank_entropy = sk.filters.rank.entropy(masked_image_8bit, mask=cropped_mask, footprint=footprint)
    mean_entropy = np.mean(bit8_rank_entropy[cropped_mask])

    # Compile entropy data into DataFrame
    entropy_data = {
        '32_bit_entropy': [bit32_entropy],
        '8_bit_entropy': [bit8_entropy],
        '8_bit_entropy_img_avg': [mean_entropy]
    }
    
    entropy_df = pd.DataFrame(entropy_data)

    return entropy_df


def calculate_image_kurtosis(image, roi_mask=None):
    """
    Calculate the kurtosis of pixel intensity values within an image, optionally
    within a specified region of interest (ROI). The function applies data type conversion,
    intensity scaling, outlier removal, and finally computes the kurtosis and other
    statistical measures.

    Parameters
    ----------
    image : numpy.ndarray
        The input image array. The image can be of any dimensional shape but must be
        compatible with the provided `roi_mask` if used.
    roi_mask : numpy.ndarray, optional
        A boolean array of the same shape as `image` that defines the ROI within the image.
        If None (default), the entire image is considered as the ROI.

    Returns
    -------
    kurtosis_df : pandas.DataFrame
        A pandas DataFrame containing the calculated kurtosis, standardized sixth moment,
        kurtosis z-score, and p-value of the kurtosis test. Each of these metrics provides
        insights into the distribution of pixel intensities within the specified ROI.

    Notes
    -----
    The function internally converts the image to 32-bit floating point for processing,
    and then to 16-bit unsigned integer for compatibility with kurtosis calculations. It also
    applies an intensity rescaling and outlier removal based on the interquartile range. The Laplace 
    distribution has a heavier tail (higher kurtosis) than the normal distribution. The uniform 
    distribution (which has negative kurtosis) has the thinnest tail.
    """

    # Handle ROI mask; create a full mask if none is provided
    roi_mask = np.ones(image.shape).astype(bool) if roi_mask is None else roi_mask.astype(bool)

    # Rescale the image and convert to 16-bit for compatibility with kurtosis calculations
    img = dtype_conversion_func(image, output_bit_depth='float32')
    scaled_img = apply_rescale_intensity(img)
    image_16bit = dtype_conversion_func(scaled_img, output_bit_depth='uint16')

    # Apply ROI mask and remove outliers based on IQR
    image_iqr = remove_outliers_iqr(image_16bit[roi_mask])

    # Calculate standard deviation and handle cases of very low variance
    std_dev = np.std(image_iqr)
    if std_dev < 2:
        img_kurtosis = np.nan
        kurtosis_z_score, p_val = np.nan, np.nan
        standardized_sixth_moment = np.nan
    else:
        # Calculate kurtosis and related statistics (kurtosis z-score and p-value, standardized sixth moment)
        img_kurtosis = stats.kurtosis(image_iqr)
        # z-score and p-value of the kurtosis test tell if the kurtosis result is close enough to normal
        kurtosis_z_score, p_val = stats.kurtosistest(image_iqr)
        # Standardized sixth moment is the hyper-kurtosis of a distribution (higher order version of kurtosis)
        sixth_moment = stats.moment(image_iqr, moment=6)
        standardized_sixth_moment = sixth_moment / (std_dev**6)

    # Compile results into a dictionary and then a DataFrame
    kurtosis_data = {
        'img_kurtosis': [img_kurtosis],
        'standardized_sixth_moment': [standardized_sixth_moment],
        'kurtosis_z_score': [kurtosis_z_score],
        'p_val': [p_val]
    }
    # Create a DataFrame from the calculated kurtosis data
    kurtosis_df = pd.DataFrame(kurtosis_data)

    return kurtosis_df


def calculate_lbp_features(image, roi_mask=None, min_object_size=3):
    """
    Calculate Local Binary Pattern (LBP) features of an image, within an optional region
    of interest (ROI). This function processes the image to compute LBP histograms and
    derives statistical measures from these histograms, such as mean, standard deviation,
    and entropy of the LBP distribution.

    Parameters
    ----------
    image : numpy.ndarray
        The input image array. The image can be of any dimensional shape.
    roi_mask : numpy.ndarray, optional
        A boolean array of the same shape as `image` that defines the ROI within the image.
        If None (default), the entire image is considered as the ROI.
    min_object_size : int, optional
        The minimum size of objects to consider within the image for LBP calculations.
        Defaults to 3.

    Returns
    -------
    lbp_features_df : pandas.DataFrame
        A pandas DataFrame containing statistical measures derived from the LBP histogram,
        including mean, standard deviation, and entropy.

    Notes
    -----
    The function performs several preprocessing steps on the image: conversion to 32-bit 
    floating point for numerical stability, rescaling of intensity values, conversion to 
    8-bit for compatibility with LBP computation, and application of the ROI mask. The LBP 
    histogram is computed within the ROI, and the resulting features provide insights into 
    the texture of the image within this region.
    """

    # Handle ROI mask; create a full mask if none is provided
    roi_mask = np.ones(image.shape).astype(bool) if roi_mask is None else roi_mask.astype(bool)

    # Rescale the image and convert to 8-bit for compatibility with LBP calculations
    img = dtype_conversion_func(image, output_bit_depth='float32')
    scaled_img = apply_rescale_intensity(img)
    image_8bit = dtype_conversion_func(scaled_img, output_bit_depth='uint8')

    # Apply the ROI mask and crop the image to the bounding box of the ROI
    masked_image_8bit, cropped_mask, _ = crop_bounding_box(image_8bit, roi_mask)

    # Calculate LBP for the masked and cropped image
    lbp = sk.feature.local_binary_pattern(masked_image_8bit, P=8, R=min_object_size)
    # Statistics of the LBP VALUES inside the ROI, and the entropy of their NORMALISED histogram (A3'', Completion
    # Spec). They were taken over the 256 histogram BIN COUNTS: lbp_mean was then exactly n_pixels / 256 (15.597656
    # = 3993/256 for one cell) -- unchanged when the texture was replaced by a constant -- and lbp_std scaled with
    # area. Two area statistics labelled as texture.
    lbp_vals = lbp[cropped_mask].ravel()
    lbp_hist, _ = np.histogram(lbp_vals, bins=np.arange(257))
    lbp_p = lbp_hist / lbp_hist.sum() if lbp_hist.sum() > 0 else lbp_hist.astype(float)
    lbp_p = lbp_p[lbp_p > 0]
    lbp_features = {
        'lbp_mean': float(lbp_vals.mean()) if lbp_vals.size else np.nan,
        'lbp_std': float(lbp_vals.std()) if lbp_vals.size else np.nan,
        'lbp_entropy': float(-np.sum(lbp_p * np.log2(lbp_p))) if lbp_p.size else np.nan,
    }

    # Convert the LBP features dictionary to a DataFrame for easier handling and integration
    lbp_features_df = pd.DataFrame([lbp_features])

    return lbp_features_df


def calculate_image_features(image, data_instance, roi_mask=None):
    """
    Calculate a comprehensive set of features for an image, combining various texture
    and statistical analyses. This function orchestrates the computation of Gray Level
    Co-occurrence Matrix (GLCM) features, image entropy, kurtosis, and Local Binary Pattern
    (LBP) features. It requires a data instance object for accessing global parameters
    relevant to the feature calculations.

    Parameters
    ----------
    image : numpy.ndarray
        The input image array. This is the primary data on which all feature calculations
        are based.
    data_instance : object
        An object containing a data repository with parameters like `object_size` and
        `ball_radius` which are used in the feature calculation processes.
    roi_mask : numpy.ndarray, optional
        A boolean array of the same shape as `image` to define the region of interest within
        the image. If None (default), the entire image is considered.

    Returns
    -------
    image_features_df : pandas.DataFrame
        A pandas DataFrame aggregating the features calculated by the individual
        functions. This DataFrame provides a comprehensive overview of the image's
        texture and statistical properties.

    Notes
    -----
    The function leverages other specialized feature calculation functions, each focusing
    on a different aspect of image analysis. The resulting feature DataFrames from these
    functions are concatenated to form a single, comprehensive DataFrame that encompasses
    a wide range of image characteristics. This approach allows for a holistic analysis
    of the image based on multiple feature sets.
    """
    # Extract required parameters from the data_instance
    object_size = data_instance.data_repository['object_size']
    ball_radius = data_instance.data_repository['ball_radius']

    # Calculate individual feature sets
    glcm_features_df = calculate_glcm_features(image, object_size, roi_mask=roi_mask)
    entropy_df = calculate_image_entropy(image, ball_radius, roi_mask=roi_mask)
    kurtosis_df = calculate_image_kurtosis(image, roi_mask=roi_mask)
    lbp_features_df = calculate_lbp_features(image, roi_mask=roi_mask, min_object_size=object_size)

    # Concatenate all feature DataFrames into a single DataFrame
    image_features_df = pd.concat([glcm_features_df, entropy_df, kurtosis_df, lbp_features_df], axis=1)

    return image_features_df


# Cell and puncta analysis functions

def cell_analysis_func(image, cell_masks, omission_mask, data_instance, progress_callback=None):
    """
    Analyzes segmented cells in a greyscale image by calculating various intensity and shape statistics
    for each cell. It leverages a binary mask to identify cell regions and performs statistical analysis
    on these regions to generate insights into cell characteristics. Optionally, an omission mask can be 
    provided to exclude specific areas from the analysis.

    Parameters
    ----------
    image : numpy.ndarray
        The original grayscale image from which cell properties are derived.
    cell_masks : numpy.ndarray
        A binary mask indicating regions identified as cells for segmentation and analysis.
    omission_mask : numpy.ndarray, optional
        A mask that specifies regions to be excluded from the analysis, if provided.
    data_instance : object
        An object that contains relevant analysis parameters, such as cell diameter and pixel size, stored within
        a data repository.

    Returns
    -------
    labeled_cells : numpy.ndarray
        An image with unique labels for each segmented cell, facilitating individual analysis.
    final_df : pandas.DataFrame
        A DataFrame containing statistical information about each segmented cell, including metrics
        like cell area, average intensity, eccentricity, and others derived from the segmented regions.

    Notes
    -----
    This function integrates multiple image processing and analysis steps:
    - Converts the cell mask to a binary format and applies contour detection based on a minimum cell area.
    - Enhances cell contours using morphological operations to improve segmentation accuracy.
    - Optionally applies an omission mask to exclude certain areas from analysis.
    - Calculates statistical metrics such as intensity mean, standard deviation, median, and total intensity,
    along with additional features for each segmented cell.
    - Utilizes background noise estimations to compute signal-to-noise ratios (SNRs) for the cells.
    - Aggregates all computed data into a comprehensive DataFrame that includes intensity statistics and additional
    calculated features, enhancing insights into cell characteristics within the analyzed image.
    """

    unique_labels = np.unique(cell_masks)[1:] # Skip the background label (0)
    is_labeled_mask = np.max(cell_masks) > 1  # Check if the mask is already labeled

    # Calculate the minimum size of a cell based on the typical cell diameter
    cell_diameter = data_instance.data_repository['cell_diameter']
    min_area = (np.pi*(cell_diameter/2)**2)//10

    if omission_mask is not None:
        binary_omission_mask = (omission_mask > 0).astype(bool)
        omission_contour_mask = opencv_contour_func(binary_omission_mask).astype(bool)

    labeled_cells = np.zeros_like(cell_masks)
    # A determinate bar over the per-cell contour/morph loop — the countable work the roadmap named.
    # `progress_callback(done, total)` matches `materialize_stack`'s signature so `PhasedProgress` /
    # the modal runner compose; None is a complete no-op (headless/batch unchanged). Batched to ~100
    # updates so a repaint-per-cell can't dominate the runtime it reports.
    _total = len(unique_labels)
    _stride = max(1, _total // 100)
    for _i, label in enumerate(unique_labels):
        # Convert the cell mask to binary for processing
        binary_cell_masks = (cell_masks == label).astype(bool)

        # Apply contour detection to the binary cell mask
        cell_contour_mask = opencv_contour_func(binary_cell_masks, min_area)

        # Apply morphological operations to refine cell contours
        cell_contour_mask = binary_morph_operation(cell_contour_mask, iterations=7, element_size=2, element_shape='Diamond', mode='Opening')

        # Apply the omission mask to the cell contour mask if provided
        if omission_mask is not None:
            cell_contour_mask = cell_contour_mask & ~omission_contour_mask

        labeled_cells[cell_contour_mask] = label

        if progress_callback is not None and (_i % _stride == 0 or _i + 1 == _total):
            progress_callback(_i + 1, _total)

    # Calculate estimates of the background noise
    img_bg_noise = np.std(image[labeled_cells == 0]) # std dev of the 'backgroud' as an estimate
    gaussian_bg_noise_est = sk.restoration.estimate_sigma(image) # skimage gaussian noise estimate

    if not is_labeled_mask:
        # Label the segmented cells
        labeled_cells = sk.measure.label(labeled_cells)

    # Measure region properties of segmented cells

    # ── 'bbox' is what makes a results row BRUSHABLE ────────────────────────────
    #
    # regionprops hands it over free, and PyCAT threw it away at every site. **A table without a
    # bbox is a table whose rows cannot be turned back into an image** — which is the difference
    # between a plot you can click and a plot you can only look at.
    #
    # It matters most in BATCH: a point in a plot built over a hundred files points at an object
    # in an image that is NOT LOADED. With the bbox, that object's region is read straight out of
    # the file. Without it, the only way back is to re-run the whole analysis.
    #
    # skimage expands 'bbox' into bbox-0..bbox-3; _normalise_bbox_columns renames them to the
    # bbox_y0/x0/y1/x1 that ObjectRef.from_row expects.
    properties = ('label', 'area', 'intensity_mean', 'axis_major_length', 'axis_minor_length', 'eccentricity', 'perimeter', 'bbox')
    df = pd.DataFrame(sk.measure.regionprops_table(labeled_cells, intensity_image=image, properties=properties))

    df = normalise_bbox_columns(df)    # bbox-0..3 -> bbox_y0..x1, so a row can be brushed
    # Initialize lists to store intensity statistics and additional features for each cell
    std_intensity_list = []
    med_intensity_list = []
    total_intensity_list = []
    feature_dfs_list = []
    
    # Iterate through each cell to calculate additional statistics and features
    for label in np.unique(labeled_cells)[1:]:
        single_cell_mask = (labeled_cells == label)
        std_intensity_list.append(np.std(image[single_cell_mask]))
        med_intensity_list.append(np.median(image[single_cell_mask]))
        total_intensity_list.append(np.sum(image[single_cell_mask]))

        # Calculate additional texture and intensity related features for the cell
        single_cell_features_df = calculate_image_features(image, data_instance, roi_mask=single_cell_mask)
        feature_dfs_list.append(single_cell_features_df)

    # Add columns for the standard deviation, median, and total intensity values to the dataframe
    df['intensity_std_dev'] = std_intensity_list
    df['intensity_median'] = med_intensity_list
    df['intensity_total'] = total_intensity_list

    # Convert cell area to microns squared using pixel size data
    df['cell_micron_area'] = df['area'] * _um2_per_px(data_instance.data_repository)

    # Add resolution information for contextual understanding
    df['image_resolution_um_per_px_sq'] = _um2_per_px(data_instance.data_repository)

    # Calculate SNR based on background noise and Gaussian noise estimation
    df['cell_snr'] = df['intensity_mean'] / img_bg_noise
    df['gaussian_snr_estimate'] = df['intensity_mean'] / gaussian_bg_noise_est

    # Combine all additional features into one DataFrame
    all_features_df = pd.concat(feature_dfs_list, ignore_index=True)
    # Merge the features DataFrame with the cell statistics DataFrame
    final_df = pd.concat([df, all_features_df], axis=1)

    # ── Name every row, so a point in a plot means an OBJECT and not a row number ──────────
    #
    # Without this, a plot's points and this table's rows are matched **by position** — and the
    # moment the table is sorted or filtered, every point still highlights something and nothing
    # looks broken. The name is built from facts that already exist: the file, the operation, and
    # the label. See `pycat.utils.entity_ref`.
    #
    # The labels-layer id is NOT set here on purpose: `run_cell_analysis_func` creates
    # 'Labeled Cell Mask' *after* this function returns, so the layer these labels belong to does
    # not exist yet. It is attached there, once it does.
    final_df = finalize_entity_table(
        final_df, 'cell_analysis',
        source_path=source_path_of(data_instance),
        frame=data_instance.data_repository.get('reference_frame'))

    return labeled_cells, final_df


def run_cell_analysis_func(mask_layer, omit_mask_layer, image_layer, data_instance, viewer):
    """
    Orchestrates comprehensive cell analysis by leveraging mask and image layers in Napari. It ensures mask and image 
    compatibility, performs cell segmentation and analysis, and visualizes results in the viewer, while saving the data
    for further use in the active data class' data repository.

    Parameters
    ----------
    mask_layer : napari.layers.Labels
        The layer containing binary mask data that differentiates cell regions from the background.
    omit_mask_layer : napari.layers.Labels, optional
        An optional layer containing masks of regions to omit from the analysis, if provided.
    image_layer : napari.layers.Image
        The layer containing the original grayscale image data used for analysis.
    data_instance : object
        An object encapsulating a repository for storing analysis results and other relevant data.
    viewer : napari.Viewer
        The viewer object used for displaying analysis results, including labeled segmented cells and statistics.

    Notes
    -----
    This function serves as the main entry point for conducting cell analysis. It ensures that the provided
    mask and image layers are compatible in shape. It then proceeds to segment and analyze the cells based on
    the provided mask, storing the results for future reference. The segmented cells are visualized in the viewer,
    and a dialog is presented with the cell statistics, facilitating an interactive analysis experience.
    """

    # Extract the actual data from the provided mask and image layers
    cell_masks = mask_layer.data
    omission_mask = omit_mask_layer.data if omit_mask_layer is not None else None
    image = image_layer.data

    # ── Handle 3D TS mask stacks (T, H, W) ───────────────────────────────
    # When the user selects the TS Cell Masks layer from keyframe Cellpose,
    # .data is a 3D (T, H, W) array. cell_analysis_func and opencv_contour_func
    # only handle 2D masks. Extract the reference frame (frame 0 by default,
    # or the stored reference frame index) as a single 2D slice.
    if cell_masks.ndim == 3:
        ref_frame = 0
        try:
            ref_frame = int(data_instance.data_repository.get('reference_frame', 0))
        except Exception:
            pass
        cell_masks = np.asarray(cell_masks[ref_frame])
    if omission_mask is not None and omission_mask.ndim == 3:
        ref_frame = 0
        omission_mask = np.asarray(omission_mask[ref_frame])

    # For image: if 3D take the same reference frame so shapes still match
    _image_for_analysis = image
    if hasattr(image, 'ndim') and image.ndim == 3:
        ref_frame_img = 0
        try:
            ref_frame_img = int(data_instance.data_repository.get('reference_frame', 0))
        except Exception:
            pass
        _image_for_analysis = np.asarray(image[ref_frame_img])

    # Check for shape compatibility between 2D mask and 2D image
    if cell_masks.shape[-2:] != _image_for_analysis.shape[-2:]:
        raise ValueError(
            "Mask and image layers must have compatible spatial dimensions! "
            f"Mask '{getattr(mask_layer, 'name', '?')}' reduced to spatial dims "
            f"{tuple(cell_masks.shape[-2:])} (full shape {tuple(mask_layer.data.shape)}); "
            f"image '{getattr(image_layer, 'name', '?')}' reduced to "
            f"{tuple(_image_for_analysis.shape[-2:])} (full shape {tuple(np.asarray(image).shape)}). "
            "Check that the mask was generated from this exact image (same H×W) "
            "and that neither was cropped, resized, or transposed.")
    if omission_mask is not None and omission_mask.shape != cell_masks.shape:
        omission_mask = None  # silently drop mismatched omission mask
    
    # Perform cell analysis on a WORKER thread behind a determinate modal bar (driven by the tool's
    # per-cell `progress_callback`), then add the layer back HERE on the main thread — the compute is
    # pure and must not touch napari off-thread. Headless (no QApplication) `run_with_progress` runs it
    # synchronously with a no-op progress, so batch/tests are byte-identical.
    from pycat.utils.qt_worker import run_with_progress
    _parent = getattr(getattr(viewer, 'window', None), '_qt_window', None)
    labeled_cell_masks, cell_df = run_with_progress(
        lambda progress: OperationService.produce(
            'feature_analysis.cell_analysis',
            {'image': _image_for_analysis, 'cell_masks': cell_masks, 'omission_mask': omission_mask,
             'data_instance': data_instance},
            {'progress_callback': progress}),
        title='Cell Analysis', text='Analysing cells…', parent=_parent)

    # Add the labeled cell masks to the viewer for visualization
    _labeled_layer = viewer.add_labels(labeled_cell_masks, name='Labeled Cell Mask')

    # NOW the layer exists, so the table can say which layer its objects live in. This is what lets
    # a click on a cell resolve to THIS mask rather than the first one open — the wrong-target bug.
    # It cannot be done inside `cell_analysis_func`: the table is built before the layer is added.
    cell_df = attach_layer_id(cell_df, _labeled_layer)

    # Store the cell statistics in the data repository
    data_instance.data_repository['cell_df'] = cell_df
    #data_instance._notify(f"cell_df has been set!")
    # Lineage: the mask is derived_from + belongs_to the image it was segmented
    # from (mark_derived tags role=mask + provenance=segmentation for the 'segment'
    # via). This lets autopopulation find "the mask for this image" structurally.
    try:
        from pycat.utils import layer_tags as _LT
        if len(viewer.layers) and image_layer is not None:
            _LT.mark_derived(viewer.layers[-1], image_layer, via='segment')
    except Exception:
        pass

    # Display the cell statistics in a popup window
    tables_info = [("Cell Statistics", cell_df)]
    window_title = "Cell Analysis"
    from pycat.ui.ui_utils import show_dataframes_dialog
    show_dataframes_dialog(window_title, tables_info)


def _finalise_puncta_table(puncta_prop_list, data_instance):
    """Concatenate the per-cell puncta tables, **name every punctum**, and store the result.

    The name is what makes a point in a puncta plot mean an *object* rather than a row number — see
    `pycat.utils.entity_ref`.

    **The parent cell is part of the name, and is not optional here.** `sk.measure.label` is called
    once per cell in the loop above, so punctum labels **restart at 1 in every cell**: punctum 1 of
    cell 1 and punctum 1 of cell 2 are different objects with the same label. Keyed on frame/label
    alone they would be the same entity — the exact guarantee identity exists to provide, broken on
    the table people brush most. `stamp_entity_ids` picks the parent column up automatically.

    No labels-layer id is attached: no open layer holds per-punctum labels (the "Cell Labeled Puncta
    Mask" is painted with CELL labels), so puncta refs stay bbox-resolvable instead of pointing at a
    layer whose numbers mean something else. See `run_puncta_analysis_func`.
    """
    puncta_df = pd.concat(puncta_prop_list, ignore_index=True)
    puncta_df = finalize_entity_table(
        puncta_df, 'puncta_analysis',
        source_path=source_path_of(data_instance),
        frame=data_instance.data_repository.get('reference_frame'))
    data_instance.set_data('puncta_df', puncta_df)
    return puncta_df


def _store_cell_puncta_stats(data_instance, label, df, labeled_puncta, image,
                             cell_xor_puncta_mask, cell_mask_holder):
    """Compute one cell's puncta and dilute-phase ('nucleoplasm') statistics and write them onto that
    cell's ``cell_df`` row, storing the frame back. Each value is coerced NaN → 0 (an absent measurement
    is 0, not a hole a later population mean would trip on). Behaviour-preserving — lifted verbatim out of
    ``puncta_analysis_func``'s per-cell loop so the loop stays within the review-length budget."""
    mpp = _um2_per_px(data_instance.data_repository)

    puncta_total_int = (df['intensity_mean'] * df['area']).sum()
    # One row per punctum, so this equals the label max -- and stays right when shape-filtered rows
    # are left out of the summary (see `flag_irregular_puncta`).
    num_puncta = len(df)
    puncta_int_dist_mean = df['intensity_mean'].mean()

    # Dilute phase (cell minus puncta)
    cell_xor_puncta_int_mean = np.mean(image[cell_xor_puncta_mask])
    cell_xor_puncta_int_std = np.std(image[cell_xor_puncta_mask])
    cell_xor_puncta_int_total = cell_xor_puncta_int_mean * np.sum(cell_xor_puncta_mask)

    stats = {
        'puncta_micron_area_mean': df['area'].mean() * mpp,
        'puncta_micron_area_std': df['area'].std() * mpp,
        'puncta_ellipticity_mean': df['ellipticity'].mean(),
        'puncta_intensity_total': puncta_total_int,
        'puncta_intensity_dist_mean': puncta_int_dist_mean,
        'number_of_puncta': num_puncta,
        'cell_xor_puncta_int_mean': cell_xor_puncta_int_mean,
        'cell_xor_puncta_int_std': cell_xor_puncta_int_std,
        'cell_xor_puncta_int_total': cell_xor_puncta_int_total,
        'cell_xor_puncta_area': np.sum(cell_xor_puncta_mask) * mpp,
        'snr_test': puncta_int_dist_mean / cell_xor_puncta_int_std,        # mean puncta int / dilute std
        'partition_test': puncta_int_dist_mean / cell_xor_puncta_int_mean,  # from mean intensities
        'partition_test_total_int': puncta_total_int / cell_xor_puncta_int_total,  # from total intensities
        'spark_score': puncta_total_int / np.sum(image[cell_mask_holder]),
        'puncta_classifier': 1 if num_puncta > 0 else 0,
    }

    cell_df = data_instance.get_data('cell_df')
    row = cell_df['label'] == label
    for col, val in stats.items():
        cell_df.loc[row, col] = val if not np.isnan(val) else 0
    data_instance.set_data('cell_df', cell_df)
    return cell_df


# ── Large irregular objects (spec Phase 4) ──────────────────────────────────────────────
# An object much larger than the measured object scale AND far from convex is an aggregate, a
# nucleolus rim or two condensates bridged by nucleoplasm -- rarely what a user means by a
# condensate. Measured on 5,581 traced objects: annotators DO trace moderately irregular puncta
# (30% of the Irregular fields' objects have solidity < 0.9), but at these thresholds no object in
# any annotated cell is flagged, and none that is flagged anywhere was traced by an annotator
# (docs/audits/region_selection_phases2-3_2026-09-29.md). So the flag catches gross aggregates
# only. Flagged rows are KEPT in puncta_df (`shape_filtered`); only the per-cell summaries leave
# them out, and only when the filter is on.
IRREGULAR_AREA_FACTOR = 4.0     # x the object area implied by the measure line
IRREGULAR_MAX_SOLIDITY = 0.8    # area / convex-hull area


def flag_irregular_puncta(df, data_instance):
    """Add ``shape_filtered``: area > IRREGULAR_AREA_FACTOR x the measured object's area and
    solidity < IRREGULAR_MAX_SOLIDITY. The object scale is ``ball_radius / 1.5`` (its definition)."""
    ball_radius = float(data_instance.data_repository.get('ball_radius') or 0)
    object_area = np.pi * (ball_radius / 1.5) ** 2
    return df.assign(shape_filtered=((df['area'] > IRREGULAR_AREA_FACTOR * object_area)
                                     & (df['solidity'] < IRREGULAR_MAX_SOLIDITY)) if object_area > 0 else False)


_BOUNDARY_NAMES = {1: 'regional', 2: 'half-max'}   # boundary_refit.BOUNDARY_REGIONAL / _LEVEL


def attach_boundary_source(df, labeled_puncta, data_instance):
    """Add ``boundary_source``: which boundary segmentation kept for each object ('regional' or
    'half-max'), read from the map condensate segmentation leaves in the repository. An object
    the map does not cover -- a mask loaded or edited by hand, or segmented before 1.6.463 -- is
    'unrecorded' rather than guessed."""
    source_map = data_instance.data_repository.get('boundary_source_map')
    names = ['unrecorded'] * len(df)
    if source_map is not None and source_map.shape == labeled_puncta.shape and len(df):
        # One pass: count each (object, code) pair, then read each object's majority code.
        inside = labeled_puncta > 0
        n_codes = 3
        counts = np.bincount(labeled_puncta[inside].astype(np.int64) * n_codes
                             + np.clip(source_map[inside], 0, n_codes - 1),
                             minlength=(int(labeled_puncta.max()) + 1) * n_codes
                             ).reshape(-1, n_codes)
        for i, lab in enumerate(df['label'].astype(int)):
            coded = counts[lab, 1:]
            if coded.sum() >= 0.5 * counts[lab].sum() and coded.sum() > 0:
                names[i] = _BOUNDARY_NAMES[int(np.argmax(coded)) + 1]
    return df.assign(boundary_source=names)


_EXCLUSION_MAPS = (('ring_rejected_map', 'ring_rejected', 'ring rejected'),
                   ('below_floor_map', 'below_contrast_floor', 'below contrast floor'))


def _local_cnr_of(labeled, cnr_map, n):
    """Each object's local CNR from the map condensate segmentation painted (NaN where unrecorded)."""
    if cnr_map is None or cnr_map.shape != labeled.shape or n == 0:
        return np.full(n, np.nan)
    import scipy.ndimage as ndi
    return np.asarray(ndi.median(cnr_map, labeled, np.arange(1, n + 1)), float)


def attach_excluded_objects(df, data_instance, cell_mask, image, cell_label, properties, labeled_puncta):
    """Add ``local_cnr``, ``ring_rejected`` and ``below_contrast_floor``, and append this cell's objects
    that condensate segmentation REMOVED -- optical halo fragments (`segmentation.halo`) and objects under
    the minimum contrast floor (`segmentation.contrast_floor`) -- as flagged rows. They are reported so a
    count difference is explainable and the floor can be judged, but they are not objects: never in the
    per-cell summaries (computed before this runs), and no label in the mask (``global_punctum_label`` 0).
    Each gets its own NEGATIVE ``label`` (-1, -2, ... per cell) so its entity id is its own and brushing
    one never selects the others."""
    repo = data_instance.data_repository
    cnr_map = repo.get('local_cnr_map')
    df = df.assign(local_cnr=_local_cnr_of(labeled_puncta, cnr_map, len(df)) if len(df) else [],
                   ring_rejected=False, below_contrast_floor=False)
    parts = [df]
    n_removed = 0
    for key, flag, source in _EXCLUSION_MAPS:
        mask = repo.get(key)
        if mask is None or mask.shape != cell_mask.shape:
            continue
        removed = sk.measure.label(np.asarray(mask, dtype=bool) & cell_mask)
        if not removed.max():
            continue
        rows = normalise_bbox_columns(pd.DataFrame(
            sk.measure.regionprops_table(removed, intensity_image=image, properties=properties)))
        rows = rows.assign(**{'micron area': rows['area'] * _um2_per_px(repo),
                              'cell label': cell_label, 'global_punctum_label': 0,
                              'label': -np.arange(n_removed + 1, n_removed + len(rows) + 1),
                              'shape_filtered': False, 'boundary_source': source,
                              'local_cnr': _local_cnr_of(removed, cnr_map, int(removed.max())),
                              'ring_rejected': False, 'below_contrast_floor': False})
        rows[flag] = True
        n_removed += len(rows)
        parts.append(rows)
    return pd.concat(parts, ignore_index=True) if len(parts) > 1 else df


def puncta_analysis_func(puncta_masks, image, labeled_cells, data_instance, progress_callback=None,
                         filter_irregular=True):
    """
    Analyzes sub-cellular objects within segmented cells, calculating properties of puncta such as area, intensity,
    and shape metrics. It associates puncta with their respective cells, computes various statistics
    on the puncta distribution within cells, and updates the cell DataFrame with these statistics.

    Parameters
    ----------
    puncta_masks : numpy.ndarray
        A binary mask indicating the locations of puncta within the image.
    image : numpy.ndarray
        The original greyscale image from which puncta properties are to be measured.
    labeled_cells : numpy.ndarray
        An image with cells labeled by unique integers, used to associate puncta with specific cells.
    data_instance : object
        An object that provides access to a data repository for storing and retrieving analysis results.
    filter_irregular : bool, optional
        Leave large irregular objects (``shape_filtered``, see `flag_irregular_puncta`) out of the
        per-cell summaries. They stay in ``puncta_df`` either way. Default True.

    Returns
    -------
    cell_labeled_puncta : numpy.ndarray
        An image where puncta are labeled according to the cell they belong to.

    Notes
    -----
    This function iterates through each labeled cell, identifying and labeling puncta within each cell.
    It calculates puncta properties (area, intensity mean, etc.) and custom metrics such as ellipticity
    and circularity. These metrics, along with cell-specific puncta statistics (like total puncta intensity
    and mean puncta area), are stored in the cell DataFrame. This function is designed to work as part of
    a larger analysis pipeline, specifically after cell segmentation and labeling have been performed.
    """
    # Initialize an array to store puncta labels corresponding to their cells
    cell_labeled_puncta = np.zeros_like(labeled_cells)
    # A parallel array where each punctum carries a GLOBALLY-unique label (not its per-cell one). The
    # per-cell labels restart at 1 in every cell, so they cannot key a click in the image; this can. The
    # `global_punctum_label` column stamped below maps each puncta_df row to its label here, so clicking a
    # punctum resolves to the right row. `_global` is the running offset that makes the labels unique.
    global_labeled_puncta = np.zeros_like(labeled_cells)
    _global = 0
    # Define the properties to measure for each object and create an empty list to store additional properties
    properties = ('label', 'area', 'intensity_mean', 'axis_major_length', 'axis_minor_length', 'eccentricity', 'perimeter', 'solidity', 'bbox')
    puncta_prop_list = []

    # A determinate bar over the per-cell puncta loop (the countable work). `progress_callback(done,
    # total)` uses the shared signature so the modal runner / PhasedProgress drive it; None is a no-op,
    # so headless and batch callers are unchanged. Batched to ~100 updates to keep repaints off the
    # critical path.
    _cell_labels = np.unique(labeled_cells)[1:]  # Skip the background label (0)
    _total = len(_cell_labels)
    _stride = max(1, _total // 100)
    # Iterate over each labeled cell to analyze puncta within
    for _i, label in enumerate(_cell_labels):
        # Create a binary mask for the current cell
        cell_mask_holder = np.zeros_like(labeled_cells)
        cell_mask_holder[labeled_cells == label] = 1
        cell_mask_holder = cell_mask_holder.astype(bool)

        # Identify puncta within the current cell
        puncta_mask_holder = (puncta_masks * cell_mask_holder).astype(bool)

        # Label puncta in the output array with the cell's label
        cell_labeled_puncta[puncta_mask_holder] = label

        # Create a mask excluding puncta to analyze 'nucleoplasm' (dilute phase) properties
        cell_xor_puncta_mask = cell_mask_holder & ~puncta_mask_holder

        # Label individual puncta within the cell for property measurements
        labeled_puncta = sk.measure.label(puncta_mask_holder)

        # Paint this cell's puncta into the GLOBAL layer with unique labels (local label + running offset),
        # so each punctum in the frame has a distinct value a click can resolve.
        _local_max = int(labeled_puncta.max())
        if _local_max:
            _pos = labeled_puncta > 0
            global_labeled_puncta[_pos] = labeled_puncta[_pos] + _global

        # Measure properties of labeled puncta
        df = pd.DataFrame(sk.measure.regionprops_table(labeled_puncta, intensity_image=image, properties=properties))
        df = normalise_bbox_columns(df)    # bbox-0..3 -> bbox_y0..x1, so a row can be brushed

        # Calculate and add custom puncta properties to the DataFrame (ellipticity, circularity, and micron area)
        df['ellipticity'] = 1 - (df['axis_minor_length'] / df['axis_major_length'])
        circularity = 4 * np.pi * df['area'] / (df['perimeter']**2)
        df['circularity'] = (circularity - np.min(circularity)) / (np.max(circularity) - np.min(circularity))
        df['micron area'] = df['area'] * _um2_per_px(data_instance.data_repository)
        df['cell label'] = label
        # The global label matching global_labeled_puncta above — the key a click in the image maps through.
        df['global_punctum_label'] = df['label'] + _global
        _global += _local_max

        # Compute this cell's puncta + dilute-phase statistics and write them onto its cell_df row.
        # Extracted to a helper so the per-cell loop stays within the review-length budget.
        df = attach_boundary_source(flag_irregular_puncta(df, data_instance), labeled_puncta, data_instance)
        _store_cell_puncta_stats(data_instance, label,
                                 df[~df['shape_filtered']] if filter_irregular else df,
                                 labeled_puncta, image, cell_xor_puncta_mask, cell_mask_holder)
        df = attach_excluded_objects(df, data_instance, cell_mask_holder, image, label, properties,
                                     labeled_puncta)

        # Append the puncta properties DataFrame to a list for later concatenation
        puncta_prop_list.append(df)

        if progress_callback is not None and (_i % _stride == 0 or _i + 1 == _total):
            progress_callback(_i + 1, _total)

    # Stash the global per-punctum labels so the orchestrator can add a pickable per-punctum layer.
    data_instance.data_repository['puncta_labels_global'] = global_labeled_puncta

    _finalise_puncta_table(puncta_prop_list, data_instance)

    return cell_labeled_puncta


def run_puncta_analysis_func(puncta_mask_layer, image_layer, data_instance, viewer, filter_irregular=True):
    """
    Orchestrates the workflow for analyzing puncta within labeled cells in an image. This function assumes
    that cell segmentation has been previously conducted and labeled cell masks are available. It utilizes
    the puncta mask and the original image to perform puncta analysis, integrating the results with the cell
    data, and then updates the viewer with new layers showing the analysis results.

    Parameters
    ----------
    puncta_mask_layer : napari.layers.Labels
        Layer containing the binary masks of puncta. Each punctum is represented as a distinct region
        in the binary mask.
    image_layer : napari.layers.Image
        Layer containing the original image data used for intensity measurements of puncta and cells.
    data_instance : object
        An instance containing a data repository where analysis results are stored and retrieved.
    viewer : napari.Viewer
        The viewer object used for visualizing analysis results. New layers will be added to this viewer
        to display the outcomes of the puncta analysis.

    Raises
    ------
    ValueError
        If the cell segmentation and puncta masks are not available, an error is raised to indicate the missing data.

    Notes
    -----
    This function directly modifies the viewer by adding new layers to visualize the results of the puncta
    analysis. It requires that the cell segmentation has been previously done to correctly associate puncta
    with their respective cells. It raises warnings if the prerequisites are not met, ensuring the user is
    aware of the expected workflow.
    """

    # Retrieve the image data and puncta masks from the provided layers
    image = image_layer.data
    puncta_masks = puncta_mask_layer.data

    # Labeled Cell Mask is created by the cell analyzer, if it is not in the viewer the function
    # will run on the entire image, however this is not the desired behavior hence we warn the user
    if 'Labeled Cell Mask' in viewer.layers:
        labeled_cells = viewer.layers['Labeled Cell Mask'].data
        # Attempt to retrieve the cell DataFrame from the data repository, if it exists
        cell_df = data_instance.get_data('cell_df', pd.DataFrame())
    else:
        # Warning message to inform the user about the preferred workflow
        napari_show_warning("Warning: This function is intended to be used after running Cell Analyzer.\n"
              "Ignore this warning if you intend on segmenting the entire image.\n"
              "Note that this may cause unintended behavior."
             )
        # Fallback behavior: create a dummy cell mask covering the entire image
        labeled_cells = np.ones_like(image).astype(int)
        labeled_cells[0:2, 0:2] = 0  # Ensure at least two labels exist
        cell_df = pd.DataFrame()  # Initialize an empty DataFrame for cell data

    # Check if prerequisites are met before proceeding
    if labeled_cells is None or puncta_masks is None:
        raise ValueError("Please ensure both cell segmentation and puncta masks are available.")
    if labeled_cells.shape != puncta_masks.shape:
        raise ValueError("Cell and puncta masks must have the same shape.")

    # Perform puncta analysis on a WORKER thread behind a determinate modal bar (driven by the tool's
    # per-cell `progress_callback`); the viewer layers below are added on the main thread. Headless it
    # runs synchronously with a no-op progress, so batch/tests are byte-identical.
    from pycat.utils.qt_worker import run_with_progress
    _parent = getattr(getattr(viewer, 'window', None), '_qt_window', None)
    cell_labeled_puncta = run_with_progress(
        lambda progress: OperationService.produce(
            'feature_analysis.condensate_analysis',
            {'puncta_masks': puncta_masks, 'image': image, 'labeled_cells': labeled_cells,
             'data_instance': data_instance},
            {'progress_callback': progress, 'filter_irregular': filter_irregular}),
        title='Condensate Analysis', text='Analysing condensates…', parent=_parent)

    # Update the viewer with new layers showing the results of the puncta analysis
    #
    # ── No `attach_layer_id` here, deliberately ────────────────────────────────────────────
    #
    # This layer's label values are **CELL** labels (`cell_labeled_puncta` paints every punctum
    # with the label of the cell containing it). The puncta table's `label` column is the punctum's
    # own per-cell label. They are different numbers, so pointing puncta refs at this layer would
    # make a click on punctum 3 highlight **cell 3** — the wrong-target bug, reintroduced by being
    # helpful.
    #
    # No open layer holds per-punctum labels, so puncta refs carry no `source_layer_id`. They stay
    # fully resolvable by bbox (`crop_for_ref` / `resolve_offline` need no labels layer at all), and
    # `resolve_in_viewer` degrades to its announced guess rather than a silent wrong answer.
    viewer.add_labels(cell_labeled_puncta.astype(int), name="Cell Labeled Puncta Mask")

    # A GLOBALLY-labeled per-punctum layer, so a click in the image resolves to the right punctum (the mask
    # above is CELL-labeled and cannot). Bound to puncta_df via `global_punctum_label` + `attach_layer_id`, so
    # a punctum keeps its identity across a save→load (the label array + the entity-stamped table both persist).
    _global_puncta = data_instance.data_repository.get('puncta_labels_global')
    if _global_puncta is not None and np.any(_global_puncta):
        _punctum_layer = viewer.add_labels(_global_puncta.astype(int), name="Condensate Labels")
        try:
            from pycat.utils.entity_ref import attach_layer_id
            attach_layer_id(data_instance.data_repository.get('puncta_df'), _punctum_layer)
        except Exception as _le:                       # broad-ok: optional_probe — the punctum layer id is best-effort
            debug_log('feature_analysis: could not bind the puncta table to the condensate-labels layer', _le)

    # Create the in-viewer "Overlay Image" exactly as in v1.0.0. This sequence
    # is byte-for-byte the released code that rendered correctly for years:
    # the KEY detail is that the (H, 2W, 3) uint8 array from create_overlay_image
    # is converted to uint16 and added WITHOUT rgb=True. napari auto-detects a
    # (H,W,3) *uint8* array as RGB but does NOT auto-RGB a *uint16* one, so the
    # uint16 array is treated as a plain multi-plane 2-D image and displays at
    # correct proportions. (An earlier "fix" in this line — dropping the uint16
    # conversion and adding rgb=True — is what produced the stretched stripe;
    # this restores the original behaviour.)
    cell_mask = (labeled_cells > 0).astype(bool)
    green_channel = dtype_conversion_func(image, output_bit_depth='uint16')
    green_channel = OperationService.produce('rescale', {'image': green_channel})
    sbs_overlay = create_overlay_image(green_channel, puncta_masks * cell_mask, alpha=0.65)
    # Add as an explicit RGB image (uint8, rgb=True). The array is (H, 2W, 3):
    # a side-by-side of the plain image and the red-overlaid image. Its pixels
    # are the SAME physical size as the source image_layer's pixels — the hstack
    # just adds more columns — so it must inherit the source's per-pixel scale.
    # Setting it explicitly (a) prevents the side-by-side being squished into one
    # image's field of view in X, and (b) marks the layer as already-scaled so
    # _align_layer_scales leaves it alone.
    sbs_overlay = np.asarray(sbs_overlay, dtype=np.uint8)
    _ov_kwargs = {'name': 'Overlay Image', 'rgb': True}
    try:
        _isc = [float(s) for s in getattr(image_layer, 'scale', [])]
        if len(_isc) >= 2 and all(np.isfinite(_isc)) and any(abs(s - 1.0) > 1e-9 for s in _isc[-2:]):
            _ov_kwargs['scale'] = _isc[-2:]
    except Exception:
        pass
    viewer.add_image(sbs_overlay, **_ov_kwargs)

    # --- Enhancement 1: bring the Step 9 fluorescence image and the puncta mask
    # to the top of the layer list (mask on top, both visible) for a quick
    # mask-over-image view using napari's own compositing.
    try:
        for _nm in (image_layer.name, puncta_mask_layer.name):
            if _nm in viewer.layers:
                _lyr = viewer.layers[_nm]
                _lyr.visible = True
                _src = list(viewer.layers).index(_lyr)
                viewer.layers.move(_src, len(viewer.layers) - 1)
    except Exception as _re:
        if os.environ.get('PYCAT_DEBUG'):
            print(f"[PyCAT overlay] layer reorder failed: {_re}")

    # --- Enhancement 2: write a flat merged grayscale+red PNG to the source
    # folder as a shareable overlay on disk (contrast-stretched so dim data is
    # visible; puncta blended red). This is a file, so napari never renders it.
    try:
        _img2d = np.squeeze(np.asarray(image))
        if _img2d.ndim != 2:
            _img2d = _img2d[tuple(0 for _ in range(_img2d.ndim - 2))]
        _m2d = np.squeeze(np.asarray(puncta_masks * cell_mask))
        if _m2d.shape != _img2d.shape:
            _m2d = np.zeros(_img2d.shape, dtype=bool)
        _m2d = _m2d > 0
        _f = np.asarray(_img2d, dtype=np.float32)
        # Contrast-stretch. Most of the frame is black background, which drags a
        # global percentile down and blows out the bright cell. Compute the
        # window over the SIGNAL pixels (non-near-zero), and use a high upper
        # percentile (99.8) so bright detail isn't clipped.
        _signal = _f[_f > (_f.max() * 0.02)] if _f.max() > 0 else _f
        if _signal.size < 100:
            _signal = _f
        _lo = float(np.percentile(_signal, 2.0))
        _hi = float(np.percentile(_signal, 99.8))
        if _hi <= _lo:
            _lo, _hi = float(_f.min()), float(_f.max())
        if _hi <= _lo:
            _hi = _lo + 1.0
        _gray = (np.clip((_f - _lo) / (_hi - _lo), 0.0, 1.0) * 255).astype(np.uint8)
        _rgb = np.stack([_gray, _gray, _gray], axis=-1)
        if _m2d.any():
            _a = 0.6
            _red = np.array([255, 0, 0], dtype=np.float32)
            _rgb[_m2d] = ((1 - _a) * _rgb[_m2d].astype(np.float32)
                          + _a * _red).astype(np.uint8)
        _src_path = (data_instance.data_repository.get('file_path')
                     or getattr(data_instance, 'filePath', '') or '')
        _base = (data_instance.data_repository.get('base_file_name')
                 or getattr(data_instance, 'base_file_name', '') or 'analysis')
        _out_dir = os.path.dirname(_src_path) if _src_path else os.getcwd()
        _out_png = os.path.join(_out_dir, f"{_base}_puncta_overlay.png")
        from skimage.io import imsave as _imsave
        _imsave(_out_png, _rgb)
        napari_show_warning(f"Overlay PNG saved: {_out_png}")
    except Exception as _pe:
        if os.environ.get('PYCAT_DEBUG'):
            print(f"[PyCAT overlay] PNG export failed: {_pe}")

    # Retrieve the updated puncta and cell DataFrames from the data repository
    cell_df = data_instance.data_repository['cell_df']
    puncta_df = data_instance.data_repository['puncta_df']
    # Display the puncta and cell statistics in a popup window
    tables_info = [("Cell Statistics", cell_df), ("Condensate Statistics", puncta_df)]
    window_title = "Analysis Results"
    from pycat.ui.ui_utils import show_dataframes_dialog
    show_dataframes_dialog(window_title, tables_info)


def mount_cellular_workspace(viewer, central_manager):
    """**The two-tier brushable cellular panel.** Two cell-level plots on the left (Csat: condensate vs
    total intensity; and dilute-vs-nucleus), the cell-wise and condensate-wise tables on the right, and TWO
    interleaved image tiers — the cell-labels layer and the global per-punctum ('Condensate Labels') layer —
    so clicking a cell OR a condensate in the image, a plot, or a table lights up the matching object
    everywhere. Called from the UI after `run_puncta_analysis_func` (it needs `central_manager.selection`,
    which the science function has no access to). Returns the workspace, or None if it cannot mount."""
    from pycat.ui.brushable_workspace import BrushableWorkspace

    service = getattr(central_manager, 'selection', None)
    dr = central_manager.active_data_class.data_repository
    cell_df = dr.get('cell_df')
    puncta_df = dr.get('puncta_df')
    if service is None or cell_df is None or len(cell_df) == 0:
        return None

    src = dr.get('file_path') or None
    ws = BrushableWorkspace(service)
    if 'puncta_intensity_total' in cell_df.columns:
        ws.add_plot(cell_df, 'intensity_total', 'puncta_intensity_total', 'cell.plot.csat',
                    title='Csat — condensate vs total intensity')
    if 'cell_xor_puncta_int_total' in cell_df.columns:
        ws.add_plot(cell_df, 'intensity_total', 'cell_xor_puncta_int_total', 'cell.plot.dilute',
                    title='Dilute phase vs total intensity')
    ws.add_table(cell_df, 'cell.table', title='Cells')
    if puncta_df is not None and len(puncta_df) > 0:
        ws.add_table(puncta_df, 'condensate.table', title='Condensates')

    if 'Labeled Cell Mask' in viewer.layers:
        ws.add_image_tier(viewer, viewer.layers['Labeled Cell Mask'], cell_df, 'cell.image',
                          label_col='label', source_path=src)
    if (puncta_df is not None and 'global_punctum_label' in getattr(puncta_df, 'columns', ())
            and 'Condensate Labels' in viewer.layers):
        ws.add_image_tier(viewer, viewer.layers['Condensate Labels'], puncta_df, 'condensate.image',
                          label_col='global_punctum_label', source_path=src, reveal='overlay')

    try:
        from pycat.utils.dock_space import mount_results_workspace
        # Replaces (and detaches) the previous run's workspace; detaches this one when its dock closes (F6).
        mount_results_workspace(central_manager, '_cellular_results_dock', viewer.window, ws,
                                name='Cellular Object Results')
    except Exception as exc:                             # broad-ok: optional_probe — no viewer window headless — the workspace is still returned
        debug_log('feature_analysis: could not dock the cellular workspace', exc)
    return ws
