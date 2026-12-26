"""Engine profile registry for F8 Live Diagnostic Workbench.

Supports:
  - 'df_ue4'  (default on feat/df-ue-gbuffer-f8): Delta Force / UE4 Deferred GBuffer & Perf
  - 'cod_iw9' (preserved for regression & cross-engine use): COD HQ / IW9 Forward+ VBR
"""
import os

from . import cod_iw9, df_ue4

DEFAULT_PROFILE = 'df_ue4'

PROFILES = {
    'df_ue4': df_ue4,
    'cod_iw9': cod_iw9,
}


def active_profile_name(explicit=None) -> str:
    name = (explicit or os.environ.get('F8_PROFILE') or DEFAULT_PROFILE).strip().lower()
    if name in ('df', 'ue', 'ue4', 'df_ue4', 'ue4_deferred'):
        return 'df_ue4'
    if name in ('cod', 'iw9', 'cod_iw9'):
        return 'cod_iw9'
    return DEFAULT_PROFILE


def get_profile(name=None):
    return PROFILES[active_profile_name(name)]


def detect_manifest_profile(man: dict, explicit=None) -> str:
    """Detect whether a manifest.json belongs to df_ue4 or cod_iw9."""
    if explicit:
        return active_profile_name(explicit)
    mp = str(man.get('profile') or '').strip().lower()
    if mp:
        return active_profile_name(mp)
    roles = {str(s.get('role') or '') for s in (man.get('slots') or [])}
    if roles & df_ue4.CORE_ROLES:
        return 'df_ue4'
    if roles & cod_iw9.CORE_ROLES:
        return 'cod_iw9'
    return active_profile_name()
