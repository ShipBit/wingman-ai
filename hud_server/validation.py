"""Validation utilities for HUD server settings."""

import ipaddress


def _get_field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def validate_hud_settings(hud_settings) -> dict:
    """Validate HUD server settings and return dict with defaults for invalid values.

    Args:
        hud_settings: Object or dict with hud_server settings attributes

    Returns:
        Dict with validated/fixed values: host, port, framerate, layout_margin, layout_spacing, screen, openxr
    """
    defaults = {
        'host': '127.0.0.1',
        'port': 7862,
        'framerate': 60,
        'layout_margin': 20,
        'layout_spacing': 15,
        'screen': 1,
    }

    openxr_defaults = {
        'enabled': True,
        'panel_width_m': 0.4,
        'panel_distance_m': 0.5,
        'panel_vertical_offset_m': -0.15,
        'anchor': 'head',
        'refresh_hz': 10,
        'opacity': 1.0,
    }

    host = _get_field(hud_settings, 'host', defaults['host'])
    port = _get_field(hud_settings, 'port', defaults['port'])
    framerate = _get_field(hud_settings, 'framerate', defaults['framerate'])
    layout_margin = _get_field(hud_settings, 'layout_margin', defaults['layout_margin'])
    layout_spacing = _get_field(hud_settings, 'layout_spacing', defaults['layout_spacing'])
    screen = _get_field(hud_settings, 'screen', defaults['screen'])

    invalid = {}

    # Validate host
    try:
        ipaddress.IPv4Address(host)
    except (ipaddress.AddressValueError, ValueError):
        invalid['host'] = (host, defaults['host'])
        host = defaults['host']

    # Validate port
    if not isinstance(port, int) or port < 1 or port > 65535:
        invalid['port'] = (port, defaults['port'])
        port = defaults['port']

    # Validate framerate
    if not isinstance(framerate, int) or framerate < 1:
        invalid['framerate'] = (framerate, defaults['framerate'])
        framerate = defaults['framerate']

    # Validate layout_margin
    if not isinstance(layout_margin, int) or layout_margin < 0:
        invalid['layout_margin'] = (layout_margin, defaults['layout_margin'])
        layout_margin = defaults['layout_margin']

    # Validate layout_spacing
    if not isinstance(layout_spacing, int) or layout_spacing < 0:
        invalid['layout_spacing'] = (layout_spacing, defaults['layout_spacing'])
        layout_spacing = defaults['layout_spacing']

    # Validate screen
    if not isinstance(screen, int) or screen < 1:
        invalid['screen'] = (screen, defaults['screen'])
        screen = defaults['screen']

    # Validate openxr
    raw_openxr = _get_field(hud_settings, 'openxr', None)
    if isinstance(raw_openxr, dict):
        oxr_get = raw_openxr.get
    elif raw_openxr is not None:
        oxr_get = lambda k, d=None: getattr(raw_openxr, k, d)
    else:
        oxr_get = lambda k, d=None: d

    oxr_enabled = oxr_get('enabled', openxr_defaults['enabled'])
    if not isinstance(oxr_enabled, bool):
        invalid['openxr.enabled'] = (oxr_enabled, openxr_defaults['enabled'])
        oxr_enabled = openxr_defaults['enabled']

    oxr_width = oxr_get('panel_width_m', openxr_defaults['panel_width_m'])
    try:
        oxr_width = float(oxr_width)
        if oxr_width <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        invalid['openxr.panel_width_m'] = (oxr_width, openxr_defaults['panel_width_m'])
        oxr_width = openxr_defaults['panel_width_m']

    oxr_dist = oxr_get('panel_distance_m', openxr_defaults['panel_distance_m'])
    try:
        oxr_dist = float(oxr_dist)
        if oxr_dist <= 0:
            raise ValueError()
    except (ValueError, TypeError):
        invalid['openxr.panel_distance_m'] = (oxr_dist, openxr_defaults['panel_distance_m'])
        oxr_dist = openxr_defaults['panel_distance_m']

    oxr_v_off = oxr_get('panel_vertical_offset_m', openxr_defaults['panel_vertical_offset_m'])
    try:
        oxr_v_off = float(oxr_v_off)
    except (ValueError, TypeError):
        invalid['openxr.panel_vertical_offset_m'] = (oxr_v_off, openxr_defaults['panel_vertical_offset_m'])
        oxr_v_off = openxr_defaults['panel_vertical_offset_m']

    oxr_anchor = oxr_get('anchor', openxr_defaults['anchor'])
    if str(oxr_anchor).lower() not in ('head', 'world'):
        invalid['openxr.anchor'] = (oxr_anchor, openxr_defaults['anchor'])
        oxr_anchor = openxr_defaults['anchor']
    else:
        oxr_anchor = str(oxr_anchor).lower()

    oxr_hz = oxr_get('refresh_hz', openxr_defaults['refresh_hz'])
    try:
        oxr_hz = int(oxr_hz)
        if oxr_hz < 1 or oxr_hz > 120:
            raise ValueError()
    except (ValueError, TypeError):
        invalid['openxr.refresh_hz'] = (oxr_hz, openxr_defaults['refresh_hz'])
        oxr_hz = openxr_defaults['refresh_hz']

    oxr_opacity = oxr_get('opacity', openxr_defaults['opacity'])
    try:
        oxr_opacity = float(oxr_opacity)
        if oxr_opacity < 0.0 or oxr_opacity > 1.0:
            raise ValueError()
    except (ValueError, TypeError):
        invalid['openxr.opacity'] = (oxr_opacity, openxr_defaults['opacity'])
        oxr_opacity = openxr_defaults['opacity']

    validated_openxr = {
        'enabled': oxr_enabled,
        'panel_width_m': oxr_width,
        'panel_distance_m': oxr_dist,
        'panel_vertical_offset_m': oxr_v_off,
        'anchor': oxr_anchor,
        'refresh_hz': oxr_hz,
        'opacity': oxr_opacity,
    }

    return {
        'host': host,
        'port': port,
        'framerate': framerate,
        'layout_margin': layout_margin,
        'layout_spacing': layout_spacing,
        'screen': screen,
        'openxr': validated_openxr,
        '_invalid': invalid,  # Track invalid values for logging
    }


def get_invalid_summary(invalid: dict) -> str:
    """Generate a formatted summary of invalid settings changes.

    Args:
        invalid: Dict of {field: (old_value, new_value)} from validate_hud_settings

    Returns:
        Formatted string for logging
    """
    if not invalid:
        return ""
    lines = ["Invalid settings detected, using defaults:"]
    lines.extend(f"  - {k}: {v[0]!r} → {v[1]!r}" for k, v in invalid.items())
    return "\n".join(lines)
