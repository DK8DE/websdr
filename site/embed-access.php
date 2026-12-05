<?php
declare(strict_types=1);
/**
 * Embed-Domain-Rechte (Origin/Referer) für media.php / live-ingest.php.
 * Policy: embed-policy.php (vom Pi generiert).
 */

function websdr_load_embed_policy(): void {
    static $done = false;
    if ($done) {
        return;
    }
    $done = true;
    $p = __DIR__ . '/embed-policy.php';
    if (is_file($p)) {
        require_once $p;
    }
    if (!defined('WEBSDR_EMBED_ALLOW_ALL')) {
        define('WEBSDR_EMBED_ALLOW_ALL', true);
    }
    if (!defined('WEBSDR_EMBED_ALLOW_ALL_DOWNLOAD')) {
        define('WEBSDR_EMBED_ALLOW_ALL_DOWNLOAD', true);
    }
    if (!defined('WEBSDR_SITE_DOWNLOAD_ENABLED')) {
        define('WEBSDR_SITE_DOWNLOAD_ENABLED', true);
    }
    if (!defined('WEBSDR_EMBED_SITES_JSON')) {
        define('WEBSDR_EMBED_SITES_JSON', '[]');
    }
}

function websdr_request_origin(): string {
    $candidates = [];
    $o = (string)($_SERVER['HTTP_ORIGIN'] ?? '');
    if ($o !== '') {
        $candidates[] = $o;
    }
    $ref = (string)($_SERVER['HTTP_REFERER'] ?? '');
    if ($ref !== '') {
        $candidates[] = $ref;
    }
    foreach ($candidates as $raw) {
        $raw = trim($raw);
        if ($raw === '') {
            continue;
        }
        $parts = parse_url($raw);
        if (!is_array($parts) || empty($parts['host'])) {
            continue;
        }
        $scheme = strtolower((string)($parts['scheme'] ?? 'https'));
        if ($scheme !== 'http' && $scheme !== 'https') {
            continue;
        }
        $host = strtolower((string)$parts['host']);
        $port = isset($parts['port']) ? (int)$parts['port'] : 0;
        $origin = $scheme . '://' . $host;
        if ($port > 0) {
            $def = ($scheme === 'https') ? 443 : 80;
            if ($port !== $def) {
                $origin .= ':' . $port;
            }
        }
        // Canonical: immer https://host für Policy-Vergleich
        $canon = 'https://' . $host;
        if ($port > 0 && $port !== 443 && $port !== 80) {
            $canon .= ':' . $port;
        }
        return $canon;
    }
    return '';
}

/** @return list<array{origin:string,archive:bool,live:bool,download:bool}> */
function websdr_embed_sites(): array {
    websdr_load_embed_policy();
    $raw = json_decode((string)WEBSDR_EMBED_SITES_JSON, true);
    if (!is_array($raw)) {
        return [];
    }
    $out = [];
    foreach ($raw as $row) {
        if (!is_array($row)) {
            continue;
        }
        $origin = (string)($row['origin'] ?? '');
        if ($origin === '') {
            continue;
        }
        $archive = !empty($row['archive']);
        $out[] = [
            'origin' => $origin,
            'archive' => $archive,
            'live' => !empty($row['live']),
            'download' => $archive && !empty($row['download']),
        ];
    }
    return $out;
}

/**
 * Ob irgendeine Policy das Recht gewährt (iframe-Fetches haben Referer=Embed-Host,
 * nicht die Parent-Domain – daher kein Origin-Match für Playback).
 *
 * @param 'archive'|'live'|'download' $right
 */
function websdr_embed_any_allows(string $right): bool {
    websdr_load_embed_policy();
    if (WEBSDR_EMBED_ALLOW_ALL) {
        if ($right === 'download') {
            return (bool)WEBSDR_EMBED_ALLOW_ALL_DOWNLOAD;
        }
        return true;
    }
    foreach (websdr_embed_sites() as $site) {
        if ($right === 'archive' && !empty($site['archive'])) {
            return true;
        }
        if ($right === 'live' && !empty($site['live'])) {
            return true;
        }
        if ($right === 'download' && !empty($site['download'])) {
            return true;
        }
    }
    return false;
}

/**
 * Download-Recht für eine vom Client gemeldete Parent-Origin (document.referrer).
 * Playback bleibt über websdr_embed_any_allows; CSP begrenzt framing.
 */
function websdr_embed_parent_allows_download(string $parentOrigin): bool {
    websdr_load_embed_policy();
    if (WEBSDR_EMBED_ALLOW_ALL) {
        return (bool)WEBSDR_EMBED_ALLOW_ALL_DOWNLOAD;
    }
    $parentOrigin = strtolower(trim($parentOrigin));
    if ($parentOrigin === '') {
        return false;
    }
    // Nur Basis-Origin akzeptieren
    if (strpos($parentOrigin, 'https://') !== 0) {
        return false;
    }
    foreach (websdr_embed_sites() as $site) {
        if (strcasecmp($site['origin'], $parentOrigin) !== 0) {
            continue;
        }
        return !empty($site['archive']) && !empty($site['download']);
    }
    return false;
}

/**
 * @param 'archive'|'live'|'download' $right
 * @deprecated Alias – Parent-Origin über Referer ist im iframe unzuverlässig
 */
function websdr_embed_origin_allows(string $right): bool {
    return websdr_embed_any_allows($right);
}
