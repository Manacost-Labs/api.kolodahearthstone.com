<?php
declare(strict_types=1);

set_error_handler(static function (int $severity, string $message, string $file, int $line): never {
    throw new ErrorException($message, 0, $severity, $file, $line);
});

// Load the real serializer without the router bootstrap, config, or database.
$source = file_get_contents(__DIR__ . '/../api/index.php');
if (!preg_match('/^const API_BASE_URL = [^;]+;/m', $source, $match)) {
    throw new RuntimeException('Cannot load API_BASE_URL');
}
eval($match[0]);
foreach (['absolute_url', 'json_field', 'constructed_card_type_label', 'constructed_formats_from_csv', 'constructed_card_to_api'] as $function) {
    if (!preg_match('/^function ' . $function . '\([^\{]*^\{.*?^\}/ms', $source, $match)) {
        throw new RuntimeException('Cannot load ' . $function);
    }
    eval($match[0]);
}

$card = [
    'card_id' => 'TEST_001',
    'collectible' => true,
    'name_en' => 'Test Card',
    'card_type' => 'minion',
    'updated_at' => '2026-12-05 00:00:00',
    'wiki_full_art_fetched_at' => '2026-12-04 10:11:12',
    'wiki_full_art_title' => 'File:Test Card.png',
    'wiki_full_art_file_page_url' => 'https://hearthstone.wiki.gg/wiki/File:Test_Card.png',
    'wiki_full_art_width' => '512',
    'wiki_full_art_height' => '400',
    'wiki_full_art_size' => '12345',
    'wiki_full_art_sha1' => str_repeat('a', 40),
    'wiki_full_art_mime' => 'image/png',
] + array_fill_keys([
    'local_crop_image_url', 'crop_image_url', 'dbf', 'slug', 'name_ru', 'text_ru', 'text_en',
    'flavor_ru', 'flavor_en', 'card_set', 'rarity', 'class_slug', 'minion_type', 'spell_school',
    'mana_cost', 'attack', 'health', 'durability', 'armor', 'artist', 'local_image_url',
    'image_url', 'local_gold_image_url', 'image_gold_url', 'image_signature_url',
    'image_diamond_url', 'animated_gold_url', 'animated_signature_url', 'animated_diamond_url',
    'source', 'wiki_page_title', 'wiki_page_url', 'created_at',
], null);

$wikiUrl = 'https://hearthstone.wiki.gg/images/Test_Card.png';
$local = '/uploads/constructed-related-wiki-full-art/TEST_001.png';
$localUrl = 'https://api.kolodahearthstone.com' . $local . '?v=2026-12-04%2010%3A11%3A12';
$origUrl = 'https://art.hearthstonejson.com/v1/orig/TEST_001.png';
$wrongScheme = 'http://art.hearthstonejson.com/v1/orig/TEST_001.png';
$wrongHost = 'https://art.hearthstonejson.com.example.test/v1/orig/TEST_001.png';
$wrongPath = 'https://art.hearthstonejson.com/v1/original/TEST_001.png';
$pathInQuery = 'https://art.hearthstonejson.com/other?source=/v1/orig/TEST_001.png';

$cases = [
    'legacy Wiki upstream' => [$wikiUrl, null, $wikiUrl, 'hearthstone.wiki.gg'],
    'legacy Wiki mirror with upstream' => [$wikiUrl, $local, $localUrl, 'hearthstone.wiki.gg'],
    'legacy Wiki mirror without upstream' => [null, $local, $localUrl, 'hearthstone.wiki.gg'],
    'legacy Wiki mirror with empty upstream' => ['', $local, $localUrl, 'hearthstone.wiki.gg'],
    'legacy Wiki mirror with omitted upstream field' => [null, $local, $localUrl, 'hearthstone.wiki.gg', true],
    'non-HTTPS upstream' => [$wrongScheme, null, $wrongScheme, 'hearthstone.wiki.gg'],
    'lookalike hostname' => [$wrongHost, null, $wrongHost, 'hearthstone.wiki.gg'],
    'lookalike path' => [$wrongPath, null, $wrongPath, 'hearthstone.wiki.gg'],
    'path only in query' => [$pathInQuery, null, $pathInQuery, 'hearthstone.wiki.gg'],
    'no art' => [null, null, null, null],
    'HearthstoneJSON original' => [$origUrl, null, $origUrl, 'hearthstonejson'],
    'local mirror of HearthstoneJSON original' => [$origUrl, $local, $localUrl, 'hearthstonejson'],
];

foreach ($cases as $label => $case) {
    [$upstream, $mirror, $expectedArt, $expectedSource] = $case;
    $artFields = ['local_wiki_full_art_url' => $mirror];
    if (!($case[4] ?? false)) {
        $artFields['wiki_full_art_url'] = $upstream;
    }
    $images = constructed_card_to_api($artFields + $card)['images'];
    $expectedMetadata = $expectedSource === null ? null : [
        'source' => $expectedSource,
        'file_title' => 'File:Test Card.png',
        'file_page_url' => 'https://hearthstone.wiki.gg/wiki/File:Test_Card.png',
        'width' => 512,
        'height' => 400,
        'size_bytes' => 12345,
        'sha1' => str_repeat('a', 40),
        'mime' => 'image/png',
    ];
    if ($images['art'] !== $expectedArt || $images['art_metadata'] !== $expectedMetadata) {
        throw new RuntimeException("$label: " . json_encode([
            'expected' => [$expectedArt, $expectedMetadata],
            'actual' => [$images['art'], $images['art_metadata']],
        ], JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES));
    }
}

echo "OK: constructed card art metadata (" . count($cases) . " cases)\n";
