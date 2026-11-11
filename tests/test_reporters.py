"""The reporter registry recognises reporters by FAMILY — any '<x>FP<n>' protein, every numbered dye family,
sensors, tags, channel tags and light lines — not a short list of the ones somebody used once."""
import pytest

from pycat.utils.reporters import find_reporter, is_reporter

pytestmark = pytest.mark.base


@pytest.mark.parametrize('stem, written, band', [
    ('In Cell 1-DAPI', 'DAPI', 'blue'),
    ('v_Hoechst 33342', 'Hoechst 33342', 'blue'),
    ('l_mTagBFP2', 'mTagBFP2', 'blue'),
    ('x_mTurquoise2', 'mTurquoise2', 'blue'),
    ('jj_mCerulean3', 'mCerulean3', 'blue'),
    ('hh_mEGFP', 'mEGFP', 'green'),
    ('z_sfGFP', 'sfGFP', 'green'),
    ('cells_mNeonGreen', 'mNeonGreen', 'green'),
    ('kk_mClover3', 'mClover3', 'green'),
    ('a_EYFP', 'EYFP', 'green'),
    ('b_mVenus', 'mVenus', 'green'),
    ('aa_msfYFP', 'msfYFP', 'green'),
    ('m_GCaMP6s', 'GCaMP6s', 'green'),
    ('ll_Fluo-4', 'Fluo-4', 'green'),
    ('d_Alexa Fluor 488', 'Alexa Fluor 488', 'green'),
    ('s_mScarlet-I', 'mScarlet-I', 'red'),
    ('y_tdTomato', 'tdTomato', 'red'),
    ('ii_mApple', 'mApple', 'red'),
    ('f_Atto565', 'Atto565', 'red'),
    ('bb_CF568', 'CF568', 'red'),
    ('i_Cy3.5', 'Cy3.5', 'red'),
    ('t_TexasRed', 'TexasRed', 'red'),
    ('dd_MitoTracker Red CMXRos', 'MitoTracker Red', 'red'),
    ('x_mKate2', 'mKate2', 'far_red'),
    ('k_iRFP670', 'iRFP670', 'far_red'),
    ('e_AF647', 'AF647', 'far_red'),
    ('g_JF646', 'JF646', 'far_red'),
    ('cc_DyLight 650', 'DyLight 650', 'far_red'),
    ('j_Cy5', 'Cy5', 'far_red'),
    ('h_SiR-DNA', 'SiR-DNA', 'far_red'),
    ('w_DRAQ5', 'DRAQ5', 'far_red'),
    ('n_HaloTag', 'HaloTag', None),
    ('im-6-FUS-PLD-10-RG5Dt40_Ch1', 'Ch1', None),
    ('s_Channel 2', 'Channel 2', None),
    ('r_w1', 'w1', None),
    ('o_488', '488', 'green'),
    ('p_Em525', 'Em525', 'green'),
    ('q_640nm', '640nm', 'far_red'),
    ('ff_brightfield', 'brightfield', 'transmitted'),
    ('gg_DIC', 'DIC', 'transmitted'),
])
def test_reporters_are_found_as_written(stem, written, band):
    hit = find_reporter(stem)
    assert hit is not None and hit[0] == written and hit[2] == band


@pytest.mark.parametrize('stem', [
    'C=10mM_MMStack_Pos0.ome', 'polyA 3 mgpmL - 1000 mM LiCl', 'sample_transfected', 'EGFPless',
    '3.30 hr_1', 'Sir_cells_10', 'Rg5-5 mgml T40_27C_1', 'Experiment 3 - 10 mM NaCl',
])
def test_sample_names_are_not_mistaken_for_reporters(stem):
    assert find_reporter(stem) is None


def test_whole_token_only():
    assert is_reporter('GFP') and is_reporter('mNeonGreen') and not is_reporter('GFP_cells')


def test_reader_recognises_the_same_reporters():
    # A metadata channel name the reader's own table does not list still gets an identity and a band.
    from pycat.utils.channel_naming import _match_fluorophore_name
    assert _match_fluorophore_name('mNeonGreen') == ('mNeonGreen', 'green')
    assert _match_fluorophore_name('JF646') == ('JF646', 'far_red')
    assert _match_fluorophore_name('DAPI') == ('DAPI', 'blue')          # the existing table still wins
