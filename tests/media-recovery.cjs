const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const src = fs.readFileSync('web/assets/message.js', 'utf8');

const id = 'msg-8842';
const timestamp = '2026-12-21T04:15:03.075882+00:00';

const item = {
    path: 'media/267d144a0a98293e7489704c9c2d226afa13bfd1dab8387e992c30430b6d239a.png',
    label: 'Image',
    size_bytes: 35154
};

const original = {
    id,
    received_at: timestamp,
    protocol: 'LRPT',
    telemetry: {type: 'satellite_media'},
    satellite: {norad_id: 59051}
};

const valid = {
    id,
    received_at: timestamp,
    media: [item],
    telemetry: {type: 'satellite_media'},
    image_product: {
        kind: 'false_color',
        variant: '221_corrected',
        algorithm: 'meteor_composite_v1'
    }
};

async function run() {
    let extra = valid;

    const context = vm.createContext({});

    const functions = vm.runInContext(
        src.split('(async () => {')[0] +
        ';({addReceptionMetadata, visibleReadings})',
        context
    );

    context.testResponse = () => extra;

    vm.runInContext(
        'json = async () => testResponse()',
        context
    );

    async function recover(change = {}, overlay = valid) {
        extra = structuredClone(overlay);
        const message = structuredClone({...original, ...change});
        await functions.addReceptionMetadata(message);
        return message;
    }

    let message = await recover();

    assert.equal(message.media[0].path, item.path);
    assert.equal(message.media[0].size_bytes, 35154);
    assert.equal(message.image_product.variant, '221_corrected');

    console.log('PASS: Recovered image loaded');

    message = await recover({media: []});
    assert.equal(message.media[0].path, item.path);

    console.log('PASS: Empty media recovered');

    const existing = {
        path: 'media/' + 'b'.repeat(64) + '.png',
        size_bytes: 100
    };

    message = await recover({media: [existing]});
    assert.equal(message.media[0].path, existing.path);

    console.log('PASS: Existing image preserved');

    for (const [label, overlay] of [
        ['Wrong ID', {...valid, id: 'msg-8843'}],
        ['Wrong timestamp', {
            ...valid,
            received_at: '2020-01-01T00:00:00Z'
        }],
        ['Unsafe path', {
            ...valid,
            media: [{...item, path: '../image.png'}]
        }],
        ['Oversized image', {
            ...valid,
            media: [{...item, size_bytes: 9 * 1024**2}]
        }],
        ['Invalid size', {
            ...valid,
            media: [{...item, size_bytes: -1}]
        }],
        ['Unsupported format', {
            ...valid,
            media: [{
                ...item,
                path: item.path.replace('.png', '.wav')
            }]
        }]
    ]) {
        message = await recover({}, overlay);
        assert.equal(message.media, undefined, label);
        console.log('PASS: ' + label + ' rejected');
    }

    message = await recover();
    extra = valid;

    await functions.addReceptionMetadata(message);

    assert.equal(message.media.length, 1);
    assert.equal(message.media[0].path, item.path);

    console.log('PASS: Repeated recovery creates no duplicate');

    extra = [item.path];

    let visible = await functions.visibleReadings([message]);
    assert.equal(visible.length, 0);

    console.log('PASS: Recovered dark image hidden');

    extra = [];

    visible = await functions.visibleReadings([message]);
    assert.equal(visible.length, 1);
    assert.equal(visible[0].media[0].path, item.path);

    console.log('PASS: Valid recovered image remains visible');

}

run().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
