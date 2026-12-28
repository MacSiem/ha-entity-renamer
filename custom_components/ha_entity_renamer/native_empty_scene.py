"""Read-only admission of an empty native scene component, with a session latch.

Loaded emptiness is distinct from an absent component. No scene is activated,
reloaded or suppressed. Any scene activity invalidates this session permanently.
"""
import asyncio
import hashlib
import threading
from pathlib import Path

from .transaction import Refused

_CORE_12_BETAS = ('2026.12.0b2', '2026.12.0b3', '2026.12.3')


class SceneWorkPending(Refused):
    """A full scene census is blocked by native platform work."""


def _need(value):
    if not value:
        raise Refused('native_empty_scene_unverified')


class NativeEmptySceneFence:
    def __init__(self, hass):
        from homeassistant.core import HomeAssistant, callback
        from .core_profile import __version__
        _need(type(hass) is HomeAssistant and __version__ in ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS)
        self.hass, self.thread = hass, threading.get_ident()
        self.changed, self.closed = False, False
        self.changed_event = asyncio.Event()
        self.removers = []
        self._b2_proof = None
        if __version__ in _CORE_12_BETAS:
            self._initialize_b2_proof()

        @callback
        def observed(event):
            data = event.data
            if (event.event_type == 'scene_reloaded' or data.get('domain') == 'scene'
                    or any(str(data.get(key, '')).startswith('scene.')
                           for key in ('entity_id', 'old_entity_id'))):
                self.changed = True
                self.changed_event.set()

        try:
            for name in ('call_service', 'service_registered', 'service_removed',
                         'scene_reloaded', 'state_changed', 'entity_registry_updated'):
                self.removers.append((name, hass.bus.async_listen(name, observed)))
            self.image = self._sample()
            self.check()
        except BaseException:
            self.close()
            raise

    def _initialize_b2_proof(self):
        """Qualify the empty-scene setup seam, never the scene write paths."""
        import homeassistant
        from homeassistant.components import scene
        from homeassistant.components.homeassistant import scene as homeassistant_scene
        from homeassistant.helpers.entity_component import EntityComponent
        from homeassistant.helpers.entity_platform import EntityPlatform
        from .native_unload_code_proof import prove_methods
        pins = {
            'components/scene/__init__.py': 'a72d27993479aaf57145e72063044713422cd7f4fb316c01341a2ad86b9e3091',
            'components/homeassistant/scene.py': '5b775cb2f508436df70b9bbdcb69b40f708d782441375d4780b96b75d742f35b',
            'helpers/entity_component.py': '93586d2486e33b6f2f987f5cf163caeda700bf00a42f91b9dd3134c7a7efd9bf',
            'helpers/entity_platform.py': '54de3720b12213c52f6420fd0864406eedd97505390aba2cb643275998bb6eeb',
        }
        refs = ((scene, 'async_setup'), (homeassistant_scene, 'async_setup_platform'),
                (EntityComponent, 'async_setup'), (EntityPlatform, 'async_setup'),
                (EntityPlatform, 'async_add_entities'))
        root = Path(homeassistant.__file__).resolve().parent
        try:
            if any(hashlib.sha256((root / path).read_bytes()).hexdigest() != digest
                   for path, digest in pins.items()):
                raise ValueError('source_changed')
            methods, codes = prove_methods(root, pins, refs)
            self._b2_proof = (root, pins, refs, methods, codes)
            self._check_b2_proof()
        except (ValueError, AttributeError, OSError, TypeError):
            _need(False)

    def _check_b2_proof(self):
        if self._b2_proof is None:
            return
        from .core_profile import __version__
        from .native_unload_code_proof import unchanged
        root, pins, refs, methods, codes = self._b2_proof
        try:
            if __version__ not in _CORE_12_BETAS or any(
                    hashlib.sha256((root / path).read_bytes()).hexdigest() != digest
                    for path, digest in pins.items()):
                raise ValueError('source_changed')
            unchanged(refs, methods, codes)
        except (ValueError, AttributeError, OSError, TypeError):
            _need(False)

    def _pending(self):
        from homeassistant.core import ServiceCall
        from .yaml_runtime_observer import _pending_native_work
        for task in asyncio.all_tasks(self.hass.loop):
            if task is asyncio.current_task() or task.done():
                continue
            node, seen = task.get_coro(), set()
            while node is not None and id(node) not in seen:
                seen.add(id(node))
                frame = getattr(node, 'cr_frame', None) or getattr(node, 'gi_frame', None)
                if frame is not None:
                    module = frame.f_globals.get('__name__', '')
                    if module in ('homeassistant.components.scene',
                                  'homeassistant.components.scene.services',
                                  'homeassistant.components.homeassistant.scene'):
                        return True
                    if (module in ('homeassistant.helpers.entity_platform',
                                   'homeassistant.helpers.entity_component')
                            and any(word in frame.f_code.co_name for word in
                                    ('reset', 'add_entit', 'remove_entit', 'setup_platform'))
                            and (frame.f_locals.get('domain') == 'scene'
                                 or getattr(frame.f_locals.get('self'), 'domain', None) == 'scene'
                                 or getattr(frame.f_locals.get('platform'), 'domain', None) == 'scene')):
                        return True
                    if module.startswith('homeassistant.'):
                        if any(isinstance(value, ServiceCall) and value.domain == 'scene'
                               for value in frame.f_locals.values()):
                            return True
                        if module == 'homeassistant.setup' and frame.f_locals.get('domain') == 'scene':
                            return True
                node = (getattr(node, 'cr_await', None) or getattr(node, 'gi_yieldfrom', None)
                        or getattr(node, 'ag_await', None))
        if _pending_native_work(self.hass, ('scene',)):
            raise SceneWorkPending('native_empty_scene_unverified')
        return False

    def _sample(self):
        from homeassistant.components.scene import DATA_COMPONENT
        from homeassistant.components.homeassistant.scene import DATA_PLATFORM
        from homeassistant.helpers.entity_component import EntityComponent, DATA_INSTANCES
        from homeassistant.helpers.entity_platform import EntityPlatform
        from .yaml_runtime_observer import _platforms_settled
        hass = self.hass
        _need(not self._pending())
        component = hass.data.get(DATA_COMPONENT)
        native = hass.data.get(DATA_PLATFORM)
        instances = hass.data.get(DATA_INSTANCES, {})
        loaded = 'scene' in hass.config.components
        _need(not hass.states.async_entity_ids('scene'))
        if not loaded:
            _need(component is None and native is None and instances.get('scene') is None
                  and not hass.services._services.get('scene'))
            return (False,)
        _need(type(component) is EntityComponent and component.hass is hass
              and component.domain == 'scene' and instances.get('scene') is component
              and _platforms_settled(component) and not tuple(component.entities)
              and type(native) is EntityPlatform)
        rows = []
        for platform in component._platforms.values():
            _need(type(platform) is EntityPlatform and platform.hass is hass
                  and platform.domain == 'scene' and type(platform.platform_name) is str
                  and bool(platform.platform_name) and not platform.entities
                  and platform._async_cancel_retry_setup is None)
            if platform.platform_name == 'homeassistant':
                _need(platform is native and platform._setup_complete)
            elif platform.platform_name == 'scene':
                _need(getattr(component.async_add_entities, '__self__', None) is platform)
            else:
                # A foreign scene platform may coexist only after setup has
                # settled with no entities. It gains no scene migration support.
                _need(platform._setup_complete)
            rows.append((id(platform), platform.platform_name, id(platform.entities),
                         id(platform.domain_entities), platform._setup_complete))
        _need(sum(platform is native for platform in component._platforms.values()) == 1)
        services = hass.services._services.get('scene', {})
        _need(all(name in services for name in ('create', 'delete', 'reload')))
        return (True, id(component), id(component._entities), id(component._platforms),
                id(instances), tuple(sorted(rows)), id(services),
                tuple(sorted((name, id(service), id(service.job), id(service.job.target),
                              id(service.schema)) for name, service in services.items())))

    def check(self):
        _need(not self.closed and not self.changed)
        self._check_b2_proof()
        if threading.get_ident() != self.thread:
            return  # Native runtime census stays on-loop; physical guards read the latch.
        from .yaml_runtime_observer import _registered_bus_remove
        for name, remove in self.removers:
            _registered_bus_remove(self.hass, remove, name)
        _need(self._sample() == self.image and not self.changed)

    def close(self):
        if not self.closed:
            self.closed = True
            for _, remove in self.removers:
                remove()
            self.removers.clear()
