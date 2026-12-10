<?php
declare(strict_types=1);
/**
 * Geschützte Auslieferung von data/ und rec/ (Dateisystem).
 * Auth: HMAC-Token (?auth= / Bearer) – kein Cookie nötig.
 * HTTP Range für <audio>.
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
// Lokaler Pi-Player (/player/) liest Live vom öffentlichen Webspace (Cross-Origin)
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Headers: Authorization, Content-Type');
if (($_SERVER['REQUEST_METHOD'] ?? '') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

$config = __DIR__ . '/player-auth.php';
if (is_file($config)) {
    require $config;
}
require_once __DIR__ . '/player-token.php';
require_once __DIR__ . '/embed-access.php';
websdr_load_embed_policy();

$enabled = defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && (
        (defined('WEBSDR_PLAYER_USERS_JSON') && WEBSDR_PLAYER_USERS_JSON !== '' && WEBSDR_PLAYER_USERS_JSON !== '[]')
        || (defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== '')
    );

$wantDownload = isset($_GET['download']) && (string)$_GET['download'] !== '' && (string)$_GET['download'] !== '0';

$tok = (string)($_GET['auth'] ?? '');
if ($tok === '') {
    $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
    if (stripos($hdr, 'Bearer ') === 0) {
        $tok = trim(substr($hdr, 7));
    }
}
$tokenInfo = websdr_parse_token($tok);
$siteAuthed = !empty($tokenInfo['ok']);
$authUser = $siteAuthed ? ($tokenInfo['user'] ?? null) : null;

$rel = (string)($_GET['f'] ?? '');
$rel = str_replace('\\', '/', $rel);
$rel = ltrim($rel, '/');
if ($rel === '' || strpos($rel, '..') !== false || strpos($rel, "\0") !== false) {
    http_response_code(400);
    exit;
}
if (!preg_match('#^(data|rec|live)/[A-Za-z0-9._/-]+$#', $rel)) {
    http_response_code(400);
    exit;
}
if (!preg_match('/\.(json|mp3|wav|ogg)$/i', $rel)) {
    http_response_code(403);
    exit;
}

$isLive = (strpos($rel, 'live/') === 0);
$isArchive = (strpos($rel, 'rec/') === 0) || (strpos($rel, 'data/') === 0);
// Branding/Station: Live-Embed braucht live_enabled aus branding.json – auch ohne Archiv-Recht
$isPublicMeta = ($rel === 'data/branding.json' || $rel === 'data/station.json');

if ($enabled && !$siteAuthed) {
    // Ohne Site-Token: Embed-Playback wenn Archiv/Live irgendwo freigegeben (CSP begrenzt framing)
    $ok = false;
    if ($isLive && websdr_embed_any_allows('live')) {
        $ok = true;
    } elseif ($isPublicMeta && (websdr_embed_any_allows('live') || websdr_embed_any_allows('archive'))) {
        $ok = true;
    } elseif ($isArchive && !$isPublicMeta && websdr_embed_any_allows('archive')) {
        $ok = true;
    }
    if (!$ok) {
        http_response_code(401);
        header('Content-Type: application/json; charset=utf-8');
        websdr_security_headers();
        header('Access-Control-Allow-Origin: *');
        echo json_encode(['ok' => false, 'error' => 'auth'], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

// Angemeldeter User: nur erlaubte Relais (Vollseite); Embeds ohne Token bleiben Domain-Policy
if ($enabled && $siteAuthed && $authUser !== null) {
    $rid = websdr_path_relay_id($rel);
    if ($rid !== '' && !websdr_user_allows_relay($authUser, $rid)) {
        http_response_code(403);
        header('Content-Type: application/json; charset=utf-8');
        websdr_security_headers();
        echo json_encode(['ok' => false, 'error' => 'relay_denied'], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

// Download-Recht: angemeldete Vollseite / Auth aus → Site-Flag;
// sonst Embed über eo= oder Request-Origin/Referer (document.referrer oft leer).
if ($wantDownload) {
    $dlOk = false;
    if ($siteAuthed || !$enabled) {
        $dlOk = (bool)WEBSDR_SITE_DOWNLOAD_ENABLED;
    }
    if (!$dlOk && $isArchive) {
        $eo = (string)($_GET['eo'] ?? '');
        if ($eo === '') {
            $eo = websdr_request_origin();
        }
        $dlOk = websdr_embed_parent_allows_download($eo);
    }
    if (!$dlOk) {
        http_response_code(403);
        header('Content-Type: application/json; charset=utf-8');
        websdr_security_headers();
        echo json_encode(['ok' => false, 'error' => 'download_denied'], JSON_UNESCAPED_UNICODE);
        exit;
    }
}

$base = realpath(__DIR__);
$path = realpath(__DIR__ . '/' . $rel);
$prefix = ($base !== false) ? ($base . DIRECTORY_SEPARATOR) : '';
if ($base === false || $path === false || $prefix === '' || strpos($path, $prefix) !== 0) {
    http_response_code(404);
    exit;
}
if (!is_file($path) || !is_readable($path)) {
    http_response_code(404);
    exit;
}

$ext = strtolower(pathinfo($path, PATHINFO_EXTENSION));
$mimes = [
    'mp3' => 'audio/mpeg',
    'wav' => 'audio/wav',
    'ogg' => 'audio/ogg',
    'json' => 'application/json; charset=utf-8',
];
$mime = $mimes[$ext] ?? 'application/octet-stream';

// relays.json für User filtern (Ausgabe + zugehörige Eingabe)
if (
    $rel === 'data/relays.json'
    && $enabled
    && $siteAuthed
    && $authUser !== null
    && $ext === 'json'
) {
    $rawJson = @file_get_contents($path);
    $data = json_decode((string)$rawJson, true);
    if (is_array($data) && isset($data['relays']) && is_array($data['relays'])) {
        $filtered = [];
        foreach ($data['relays'] as $row) {
            if (!is_array($row)) {
                continue;
            }
            $id = (string)($row['id'] ?? '');
            $parent = (string)($row['parent_id'] ?? '');
            $check = $id;
            if (($row['kind'] ?? '') === 'input' && $parent !== '') {
                $check = $parent;
            }
            if ($id !== '' && websdr_user_allows_relay($authUser, $check)) {
                $filtered[] = $row;
            }
        }
        $data['relays'] = $filtered;
        $body = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        if ($body === false) {
            http_response_code(500);
            exit;
        }
        header('Accept-Ranges: none');
        header('Content-Type: application/json; charset=utf-8');
        header('Content-Length: ' . strlen($body));
        header('Content-Disposition: inline');
        websdr_security_headers();
        echo $body;
        exit;
    }
}

$size = filesize($path);
if ($size === false) {
    http_response_code(500);
    exit;
}

$start = 0;
$end = $size - 1;
$httpRange = $_SERVER['HTTP_RANGE'] ?? '';
if ($httpRange !== '' && preg_match('/bytes=(\d*)-(\d*)/', $httpRange, $m)) {
    if ($m[1] !== '') {
        $start = (int)$m[1];
    }
    if ($m[2] !== '') {
        $end = (int)$m[2];
    }
    if ($start > $end || $start >= $size) {
        http_response_code(416);
        header("Content-Range: bytes */{$size}");
        exit;
    }
    if ($end >= $size) {
        $end = $size - 1;
    }
    http_response_code(206);
    header("Content-Range: bytes {$start}-{$end}/{$size}");
}

$length = $end - $start + 1;
header('Accept-Ranges: bytes');
header('Content-Type: ' . $mime);
header('Content-Length: ' . $length);
if ($wantDownload) {
    $bn = basename($path);
    header('Content-Disposition: attachment; filename="' . str_replace('"', '', $bn) . '"');
} else {
    header('Content-Disposition: inline');
}
websdr_security_headers();

$fp = fopen($path, 'rb');
if ($fp === false) {
    http_response_code(500);
    exit;
}
if ($start > 0) {
    fseek($fp, $start);
}
$left = $length;
while ($left > 0 && !feof($fp)) {
    $chunk = fread($fp, min(8192, $left));
    if ($chunk === false || $chunk === '') {
        break;
    }
    echo $chunk;
    $left -= strlen($chunk);
}
fclose($fp);
