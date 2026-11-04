/**
 * Regression coverage for the drop-zone copy: it names input formats, so it may
 * name only the ones this build's capability probe actually kept. The published
 * image has no RAW delegate, yet the copy advertised RAW regardless.
 *
 *   node --test tests/drop-copy.test.mjs
 *
 * The builders live in one inline <script> with no module boundary, so they are
 * lifted out of the page and run here against injected capability sets — the
 * same sets loadConfig() fills from GET /config.
 *
 * Zero dependencies: node:test + node:assert only.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const HTML = readFileSync(process.env.MAGICFLOW_UI_SOURCE ||
    new URL('../app/static/index.html', import.meta.url), 'utf8');

const RAW = ['.cr2', '.cr3', '.nef', '.arw', '.dng'];
const STILLS = ['.png', '.jpg', '.jpeg', '.webp', '.heic', '.heif', '.psd', '.gif'];
const SPLITTABLE = ['.gif', '.webp', '.apng', '.png', '.tif', '.tiff', '.pdf', '.mp4', '.webm'];
const MODES = ['combine', 'extract', 'convert'];

/** The page's drop-copy builders, running against injected capability sets. */
function loadBuilders({ allowed, raw = RAW, splittable = SPLITTABLE }) {
    const slice = (marker, end) => {
        const start = HTML.indexOf(marker);
        assert.notEqual(start, -1, `"${marker}" is missing from the page`);
        const stop = HTML.indexOf(end, start);
        assert.notEqual(stop, -1, `"${end}" is missing from the page`);
        return HTML.slice(start, stop + end.length);
    };
    const source = [
        slice('const FORMAT_LABELS = {',
            'const formatNames = exts => [...new Set([...exts].map(formatLabel))];'),
        slice('const DROP_FORMAT_GROUPS = {',
            'const dropSubtitle = mode => DROP_SUBTITLE[mode](dropFormatNames(mode));'),
    ].join('\n');
    return new Function('RAW_EXTS', 'ALLOWED_EXTS', 'EXPLODE_EXTS',
        `${source};
        return { dropSubtitle, dropFormatNames, formatNames };`
    )(new Set(raw), new Set(allowed), new Set(splittable));
}

const subtitlesFor = options => {
    const { dropSubtitle } = loadBuilders(options);
    return Object.fromEntries(MODES.map(mode => [mode, dropSubtitle(mode)]));
};

test('a build whose probe kept camera RAW still names it', () => {
    const copy = subtitlesFor({ allowed: [...STILLS, ...RAW] });
    assert.match(copy.combine, /\bRAW\b/);
    assert.match(copy.convert, /\bRAW\b/);
});

test('a build without the RAW delegate stops advertising RAW', () => {
    // The published image: ufraw-batch is absent, so /config returns no RAW
    // extension and reports unavailable["input:raw"] with the reason.
    const copy = subtitlesFor({ allowed: STILLS });
    for (const mode of MODES) {
        assert.doesNotMatch(copy[mode], /\bRAW\b/,
            `${mode} copy still advertises RAW: ${copy[mode]}`);
    }
    assert.match(copy.combine, /\bPNG\b/);  // the formats it does have survive
});

test('the registry derives its drop copy rather than writing formats into it', () => {
    // The defect this pins: three hand-written sentences that no capability
    // could ever withdraw.
    const written = [...HTML.matchAll(/^\s*subtitle:\s*(.+),\s*$/gm)].map(match => match[1]);
    assert.equal(written.length, MODES.length);
    for (const value of written) {
        assert.match(value, /^dropSubtitle\(/, `drop copy is a hard-coded string: ${value}`);
    }
});

test('the markup fallback matches what the builders produce before /config arrives', () => {
    // The in-markup sentence is what a page shows until loadConfig() answers, so
    // it has to agree with the computed fallback or the text visibly rewrites.
    const markup = HTML.match(/<p id="drop-subtitle"[^>]*>\s*([^<]+?)\s*<\/p>/)[1];
    assert.equal(markup, subtitlesFor({ allowed: [...STILLS, ...RAW] }).combine);
});

test('extract offers exactly the formats the probe said it can split', () => {
    const { dropFormatNames, formatNames } = loadBuilders({ allowed: STILLS });
    assert.deepEqual(dropFormatNames('extract'), formatNames(SPLITTABLE));

    const reduced = subtitlesFor({ allowed: STILLS, splittable: ['.gif', '.webp'] });
    assert.equal(reduced.extract, 'Splits GIF and WebP into individual frames.');
    assert.doesNotMatch(reduced.extract, /\bPDF\b/);
});

test('a withdrawn format leaves the sentence reading correctly', () => {
    const { dropSubtitle } = loadBuilders({ allowed: [...STILLS, ...RAW] });
    assert.equal(dropSubtitle('convert'),
        'Drop images to convert them all to one format. RAW, HEIC and PSD accepted as input.');

    const noHeic = loadBuilders({ allowed: ['.png', '.psd', ...RAW] });
    assert.equal(noHeic.dropSubtitle('convert'),
        'Drop images to convert them all to one format. RAW and PSD accepted as input.');

    const onlyPsd = loadBuilders({ allowed: ['.png', '.psd'] });
    assert.equal(onlyPsd.dropSubtitle('convert'),
        'Drop images to convert them all to one format. PSD accepted as input.');
});

test('one format spelled two ways is named once', () => {
    const { formatNames } = loadBuilders({ allowed: STILLS });
    assert.deepEqual(formatNames(['.tif', '.tiff', '.jpg', '.jpeg', '.png']),
        ['TIFF', 'JPEG', 'PNG']);
});
