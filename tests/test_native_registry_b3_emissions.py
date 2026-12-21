"""Real b3 entity-ID emissions and persisted registry round trip."""
import asyncio
import hashlib
import importlib
import json
from pathlib import Path
from unittest.mock import patch

import test_native_template_consumers as fixture


class B3RegistryEmissions(fixture.NativeTemplateConsumerTests):
    async def test_native_forward_inverse_persisted_and_scope(self):
        # The product reads the Core profile; 2026.12.0 runs on the 2026.12.0b3 profile.
        __version__ = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.core_profile').__version__
        from homeassistant.core import callback
        if __version__ not in ('2026.12.0b3', '2026.12.3'):
            self.skipTest('Core 2026.12 profile only')
        await self.prepare('yaml', validate=False)
        hass = self.f.hass
        package = fixture.fixture.fixtures.PACKAGE
        native = importlib.import_module(package + '.native_registry')
        classifier = importlib.import_module(package + '.native_rename_emission_classifier')
        transition = importlib.import_module(package + '.native_registry_transition')
        io = native.NativeRegistryIO(hass)
        old, new = self.source_id, 'sensor.b3_native_destination'
        row = self.f.entity.async_get(old)
        before = io.row('entity', row.id)
        after = dict(before, entity_id=new)
        change = native.PreparedRegistryChange('entity', row.id, json.dumps(before), json.dumps(after))
        guard = lambda: None
        # Since 5.0.0 a newer beta (b4) resolves to the b3 profile; a Core below
        # MINIMUM has no profile and must still be refused.
        with patch('homeassistant.const.__version__', '2025.5.0'):
            with self.assertRaisesRegex(classifier.NativeRenameEmissionError, 'runtime_unavailable'):
                await classifier.NativeRenameEmissions.prepare(io, change, after, guard=guard)
        invalid = native.PreparedRegistryChange('entity', row.id, json.dumps(before),
            json.dumps(dict(after, name='Changed')))
        with self.assertRaises(classifier.NativeRenameEmissionError):
            await classifier.NativeRenameEmissions.prepare(io, invalid, invalid.after, guard=guard)
        events = []
        @callback
        def observe(event):
            if event.data.get('entity_id') in (old, new):
                events.append(event)
        remove = hass.bus.async_listen('state_changed', observe)
        self.addCleanup(remove)
        await io.flush('entity')
        path = Path(self.f.entity._store.path)
        original = path.read_bytes()
        self.assertEqual((json.loads(original)['version'], json.loads(original)['minor_version']), (1, 24))
        def validate(source, result, direction):
            def target(raw):
                return next(x for x in json.loads(raw)['data']['entities'] if x['id'] == row.id)
            digest = lambda raw: hashlib.sha256(raw).hexdigest()
            audit = transition.NativeRegistryEffectAudit('entity', row.id, direction,
                digest(source), digest(result), transition.prepared_registry_digest(change),
                target(source).get('modified_at'), target(result).get('modified_at'))
            transition.validate_registry_transition(source, result, change, version=__version__,
                direction=direction, native_effect_audit=audit)
            return audit
        witness = await classifier.NativeRenameEmissions.prepare(io, change, after, guard=guard)
        self.addCleanup(witness.close)
        witness.mutate()
        proof = await witness.finish()
        self.assertEqual((proof['rename_remove'], proof['rename_add']), (1, 1))
        self.assertTrue(proof['source_tasks_complete'] and proof['dispatches_complete'])
        self.assertEqual(len([e for e in events if witness.is_owned_rename(e)]), 2)
        await io.flush('entity')
        forward = path.read_bytes()
        validate(original, forward, 'forward')
        reverse = await classifier.NativeRenameEmissions.prepare(io, change, before, guard=guard)
        self.addCleanup(reverse.close)
        reverse.mutate()
        inverse = await reverse.finish()
        self.assertEqual((inverse['rename_remove'], inverse['rename_add']), (1, 1))
        self.assertEqual(len([e for e in events if reverse.is_owned_rename(e)]), 2)
        await io.flush('entity')
        restored = path.read_bytes()
        validate(forward, restored, 'reverse')
        self.assertEqual(io.row('entity', row.id)['entity_id'], old)
        self.assertEqual(io.row('entity', row.id)['area_id'], before['area_id'])
        self.assertEqual(io.row('entity', row.id)['labels'], before['labels'])
        with self.assertRaises(transition.RegistryTransitionError):
            transition.validate_registry_transition(original, forward, change, version='2026.12.0b4',
                direction='forward', native_effect_audit=validate(original, forward, 'forward'))
        await self.emit(5)
