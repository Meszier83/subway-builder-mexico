"""Demand defaults shared by compilation, Wizard and reference preview."""
import math
import warnings

# Shared compilation default; the user confirmed the candidate works in-game.
# Leave unspecified modes absent so only explicit legacy choices are persisted.
DEFAULT_OD_ALLOCATION = 'balanced_integer_v1'
DEFAULT_DRIVING_SPEED_MULTIPLIER = 1.0
MIN_DRIVING_SPEED_MULTIPLIER = 0.25
MAX_DRIVING_SPEED_MULTIPLIER = 2.5


def validate_od_allocation_mode(value):
    if value not in ('legacy', 'balanced_integer_v1'):
        raise ValueError(f'Unknown O/D allocation mode: {value}')
    return value


def validate_routing_config(config):
    """Validate optional per-city OSRM routing settings and return the normalized multiplier."""
    routing = config.get('routing', {})
    if routing is None:
        return DEFAULT_DRIVING_SPEED_MULTIPLIER
    if not isinstance(routing, dict):
        raise ValueError('routing must be a mapping')
    if 'include_driving_path' in routing and type(routing['include_driving_path']) is not bool:
        raise ValueError('routing.include_driving_path must be a boolean')
    speed_mult = routing.get('driving_speed_multiplier')
    if speed_mult is None:
        return DEFAULT_DRIVING_SPEED_MULTIPLIER
    if (isinstance(speed_mult, bool) or not isinstance(speed_mult, (int, float))
            or not math.isfinite(speed_mult)
            or not (MIN_DRIVING_SPEED_MULTIPLIER <= float(speed_mult) <= MAX_DRIVING_SPEED_MULTIPLIER)):
        raise ValueError(
            f'routing.driving_speed_multiplier must be finite and between '
            f'{MIN_DRIVING_SPEED_MULTIPLIER} and {MAX_DRIVING_SPEED_MULTIPLIER}'
        )
    return float(speed_mult)


def apply_demand_defaults(config):
    """Enable v2 demand by default unless a project explicitly specifies legacy."""
    city = config.setdefault('city', {})
    macro = config.setdefault('macroeconomics', {})
    demand = config.setdefault('demand', {})
    city.setdefault('residential_placement', 'official_blocks')
    macro.setdefault('residential_employment', 'census_employed')
    macro.setdefault('workplace_employment', 'auto')
    if 'engine' not in demand:
        demand['engine'] = 'v2'
    elif demand.get('engine') == 'legacy':
        warnings.warn(
            "demand.engine='legacy' is deprecated and will be removed in a future release; "
            "migrate to demand.engine='v2'.",
            DeprecationWarning,
            stacklevel=2,
        )
    return config
