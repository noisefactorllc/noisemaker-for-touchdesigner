"""Isolated immutable legacy 1.x edition store for `shaders 1*` pragmas.

Reads ONLY from `td/noisemaker/legacy_1x/{editions,catalog,shaders}.json` and
never falls back to the rolling 2.x `effects/` or `shaders/effects/` trees.
"""
import json
import os
import re

_LEGACY_1X_SHADERS_RE = re.compile(r'^1(?:\.(?:0|[1-9][0-9]*)){0,2}$')

_STORE_CACHE = None
_REGISTRY_CACHE = {}


class LegacyEditionError(ValueError):
    """Raised when a requested `shaders` edition is not bundled."""


def default_legacy_1x_root():
    return os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'legacy_1x'))


def is_legacy_1x_pragma(value):
    return isinstance(value, str) and _LEGACY_1X_SHADERS_RE.match(value) is not None


def is_legacy_1x_edition(graph_or_version):
    if isinstance(graph_or_version, str):
        return is_legacy_1x_pragma(graph_or_version)
    if isinstance(graph_or_version, dict):
        return is_legacy_1x_pragma(graph_or_version.get('shaders'))
    shaders = getattr(graph_or_version, 'shaders', None)
    return is_legacy_1x_pragma(shaders)


def _load_store(root=None):
    global _STORE_CACHE
    if root is None and _STORE_CACHE is not None:
        return _STORE_CACHE
    base = root or default_legacy_1x_root()
    with open(os.path.join(base, 'editions.json'), 'r', encoding='utf-8') as fh:
        editions_doc = json.load(fh)
    with open(os.path.join(base, 'catalog.json'), 'r', encoding='utf-8') as fh:
        catalog = json.load(fh)
    with open(os.path.join(base, 'shaders.json'), 'r', encoding='utf-8') as fh:
        shaders = json.load(fh)
    store = {
        'lines': editions_doc.get('lines') or {},
        'editions': editions_doc.get('editions') or {},
        'catalog': catalog,
        'shaders': shaders,
    }
    if root is None:
        _STORE_CACHE = store
    return store


def resolve_edition_version(pragma_version, root=None):
    """Resolve a pragma string ('1', '1.5', '1.0', '1.0.353', ...) to its exact bundled version."""
    if not isinstance(pragma_version, str) or not pragma_version:
        raise LegacyEditionError(
            'ERR_UNSUPPORTED_SHADERS_EDITION: shaders edition must be a non-empty version string'
        )
    store = _load_store(root)
    resolved = store['lines'].get(pragma_version)
    if not resolved or resolved not in store['editions']:
        supported = ', '.join(sorted(store['lines'].keys()))
        raise LegacyEditionError(
            f"ERR_UNSUPPORTED_SHADERS_EDITION: shaders edition '{pragma_version}' is not bundled "
            f"(bundled: {supported})"
        )
    return resolved


def get_legacy_edition(pragma_version, root=None):
    """Return metadata for a bundled immutable 1.x edition."""
    store = _load_store(root)
    version = resolve_edition_version(pragma_version, root=root)
    ed = store['editions'][version]
    return {
        'version': ed['version'],
        'tag': ed['tag'],
        'revision': ed['revision'],
        'contentDigest': ed['contentDigest'],
        'effectCount': len(ed['effects']),
        'shaderCount': len(ed['shaders']),
    }


def get_legacy_registry(pragma_version, root=None):
    """Return an isolated EffectRegistry populated strictly from the bundled 1.x edition."""
    version = resolve_edition_version(pragma_version, root=root)
    if root is None and version in _REGISTRY_CACHE:
        return _REGISTRY_CACHE[version]
    from .lang.effect_registry import EffectRegistry
    store = _load_store(root)
    ed = store['editions'][version]
    catalog = store['catalog']
    shaders_by_effect = {}
    for shader_key in sorted(ed['shaders'].keys()):
        eff_key, sep, prog_name = shader_key.rpartition('/')
        if sep and prog_name:
            shaders_by_effect.setdefault(eff_key, {})[prog_name] = {}
    reg = EffectRegistry()
    for eff_key in sorted(ed['effects'].keys()):
        defn = catalog[ed['effects'][eff_key]]
        if 'shaders' not in defn and eff_key in shaders_by_effect:
            defn = dict(defn)
            defn['shaders'] = shaders_by_effect[eff_key]
        reg.register(defn)
    if root is None:
        _REGISTRY_CACHE[version] = reg
    return reg


def get_legacy_shader(pragma_version, namespace, func, prog_name, root=None):
    """Return the immutable transpiled TD `.frag` source for a bundled 1.x pass, or None."""
    store = _load_store(root)
    version = resolve_edition_version(pragma_version, root=root)
    ed = store['editions'][version]
    key = f'{namespace}/{func}/{prog_name}'
    h = ed['shaders'].get(key)
    if h is None:
        return None
    return store['shaders'].get(h)


def get_legacy_shader_hash(pragma_version, namespace, func, prog_name, root=None):
    """Return the content hash for a bundled 1.x pass shader, or None."""
    store = _load_store(root)
    version = resolve_edition_version(pragma_version, root=root)
    ed = store['editions'][version]
    return ed['shaders'].get(f'{namespace}/{func}/{prog_name}')


def get_legacy_uniform_layout(pragma_version, namespace, func, root=None):
    """Return the bundled 1.x std140 uniformLayout for an effect, or None."""
    store = _load_store(root)
    version = resolve_edition_version(pragma_version, root=root)
    ed = store['editions'][version]
    h = ed['effects'].get(f'{namespace}/{func}')
    if h is None:
        return None
    defn = store['catalog'].get(h)
    return defn.get('uniformLayout') if isinstance(defn, dict) else None
