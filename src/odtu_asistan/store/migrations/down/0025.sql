UPDATE items SET baseline = (SELECT b.baseline FROM items_baseline_0025 b WHERE b.id = items.id)
    WHERE id IN (SELECT id FROM items_baseline_0025);
DROP TABLE items_baseline_0025;
DELETE FROM meta WHERE key = 'moodle_synced_modules';
