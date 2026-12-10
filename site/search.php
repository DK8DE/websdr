<?php
declare(strict_types=1);
/**
 * Online-Transkript-Suche über data/transcripts-search.sqlite (FTS5).
 * Auth wie media.php (HMAC-Token), nur SELECT.
 * Rufzeichen: Query-Expansion (kompakt / gespaced / bunched), AND→OR-Fallback.
 */
require_once __DIR__ . '/security-headers.php';
websdr_security_headers();
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Headers: Authorization, Content-Type');
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: private, no-store, max-age=0');
if (($_SERVER['REQUEST_METHOD'] ?? '') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

$config = __DIR__ . '/player-auth.php';
if (is_file($config)) {
    require $config;
}
require_once __DIR__ . '/player-token.php';

$enabled = defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && (
        (defined('WEBSDR_PLAYER_USERS_JSON') && WEBSDR_PLAYER_USERS_JSON !== '' && WEBSDR_PLAYER_USERS_JSON !== '[]')
        || (defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== '')
    );

$authUser = null;
if ($enabled) {
    $tok = (string)($_GET['auth'] ?? '');
    if ($tok === '') {
        $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (stripos($hdr, 'Bearer ') === 0) {
            $tok = trim(substr($hdr, 7));
        }
    }
    $parsed = websdr_parse_token($tok);
    if (empty($parsed['ok'])) {
        http_response_code(401);
        echo json_encode(['ok' => false, 'error' => 'auth'], JSON_UNESCAPED_UNICODE);
        exit;
    }
    $authUser = $parsed['user'] ?? null;
}

if (!extension_loaded('pdo_sqlite')) {
    http_response_code(503);
    echo json_encode(['ok' => false, 'error' => 'pdo_sqlite'], JSON_UNESCAPED_UNICODE);
    exit;
}

$q = trim((string)($_GET['q'] ?? ''));
$from = substr(trim((string)($_GET['from'] ?? '')), 0, 10);
$to = substr(trim((string)($_GET['to'] ?? '')), 0, 10);
$limit = (int)($_GET['limit'] ?? 50);
if ($limit < 1) {
    $limit = 50;
}
if ($limit > 200) {
    $limit = 200;
}

function websdr_query_tokens(string $raw): array
{
    $buf = '';
    $len = strlen($raw);
    for ($i = 0; $i < $len; $i++) {
        $ch = $raw[$i];
        $o = ord($ch);
        if (preg_match('/[A-Za-z0-9_\\-\\.@\\/]/', $ch) || $o > 127) {
            $buf .= $ch;
        } elseif (ctype_space($ch)) {
            $buf .= ' ';
        }
    }
    $parts = preg_split('/\\s+/', trim($buf), -1, PREG_SPLIT_NO_EMPTY) ?: [];
    $out = [];
    foreach ($parts as $p) {
        $token = str_replace('"', '', $p);
        if ($token !== '') {
            $out[] = $token;
        }
    }
    return $out;
}

function websdr_is_callsign_token(string $token): bool
{
    $s = preg_replace('/[^A-Za-z0-9]/', '', $token) ?? '';
    if (preg_match('/^[A-Za-z]{1,2}\\d[A-Za-z]{1,4}$/', $s)) {
        return true;
    }
    return (bool)preg_match('/^[A-Za-z]{1,2}\\d$/', $s);
}

function websdr_callsign_variants(string $token): array
{
    $s = strtoupper(preg_replace('/[^A-Za-z0-9]/', '', $token) ?? '');
    $vars = [$s];
    if (preg_match('/^([A-Z]{1,2})(\\d)([A-Z]{1,4})$/', $s, $m)) {
        $vars[] = implode(' ', str_split($s));
        $vars[] = $m[1] . ' ' . $m[2] . ' ' . $m[3];
    } elseif (preg_match('/^([A-Z]{1,2})(\\d)$/', $s, $m)) {
        $vars[] = implode(' ', str_split($s));
        $vars[] = $m[1] . ' ' . $m[2];
    }
    return array_values(array_unique($vars));
}

function websdr_umlaut_variants(string $token): array
{
    $out = [$token];
    $low = mb_strtolower($token, 'UTF-8');
    $pairs = [['ä', 'ae'], ['ö', 'oe'], ['ü', 'ue'], ['ß', 'ss']];
    foreach ($pairs as [$a, $b]) {
        if (mb_strpos($low, $a, 0, 'UTF-8') !== false) {
            $out[] = str_replace($a, $b, $low);
        }
        if (mb_strpos($low, $b, 0, 'UTF-8') !== false) {
            $out[] = str_replace($b, $a, $low);
        }
    }
    return array_values(array_unique($out));
}

function websdr_token_group(string $token): string
{
    $variants = websdr_is_callsign_token($token)
        ? websdr_callsign_variants($token)
        : websdr_umlaut_variants($token);
    $parts = [];
    foreach ($variants as $v) {
        if ($v === '') {
            continue;
        }
        if (strlen($v) >= 2 && strpos($v, ' ') === false) {
            $parts[] = '"' . $v . '"*';
            $parts[] = '"' . $v . '"';
        } else {
            $parts[] = '"' . $v . '"';
        }
    }
    $parts = array_values(array_unique($parts));
    if (!$parts) {
        return '';
    }
    return '(' . implode(' OR ', $parts) . ')';
}

function websdr_fts_match(string $raw, string $mode = 'and'): string
{
    $parts = websdr_query_tokens($raw);
    if (!$parts) {
        return '';
    }
    $groups = [];
    foreach ($parts as $p) {
        $g = websdr_token_group($p);
        if ($g !== '') {
            $groups[] = $g;
        }
    }
    if (!$groups) {
        return '';
    }
    $join = $mode === 'or' ? ' OR ' : ' AND ';
    return implode($join, $groups);
}

function websdr_classify_query(string $raw): string
{
    $parts = websdr_query_tokens($raw);
    if ($parts && count(array_filter($parts, 'websdr_is_callsign_token')) === count($parts)) {
        return 'callsign';
    }
    return 'text';
}

$matchAnd = websdr_fts_match($q, 'and');
if ($matchAnd === '') {
    echo json_encode(['ok' => true, 'q' => $q, 'hits' => [], 'count' => 0, 'match_mode' => 'strict'], JSON_UNESCAPED_UNICODE);
    exit;
}

$dbPath = realpath(__DIR__ . '/data/transcripts-search.sqlite');
$base = realpath(__DIR__);
if ($dbPath === false || $base === false || strpos($dbPath, $base . DIRECTORY_SEPARATOR) !== 0) {
    http_response_code(404);
    echo json_encode(['ok' => false, 'error' => 'db_missing'], JSON_UNESCAPED_UNICODE);
    exit;
}

try {
    $pdo = new PDO('sqlite:' . $dbPath, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    $pdo->exec('PRAGMA query_only=ON');
} catch (Throwable $e) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'db_open'], JSON_UNESCAPED_UNICODE);
    exit;
}

function websdr_search_rows(PDO $pdo, string $match, string $from, string $to, int $limit): array
{
    $sql = 'SELECT h.stem, h.relay, h.day, h.start_utc, h.duration_s, h.mp3, h.relay_name, h.text_snip, h.text
            FROM hits h
            WHERE h.stem IN (SELECT stem FROM hits_fts WHERE hits_fts MATCH :match)';
    $params = [':match' => $match];
    if ($from !== '') {
        $sql .= ' AND h.day >= :dfrom';
        $params[':dfrom'] = $from;
    }
    if ($to !== '') {
        $sql .= ' AND h.day <= :dto';
        $params[':dto'] = $to;
    }
    $sql .= ' ORDER BY h.start_utc DESC LIMIT ' . (int)$limit;
    $stmt = $pdo->prepare($sql);
    $stmt->execute($params);
    return $stmt->fetchAll();
}

$matchMode = 'strict';
try {
    $rows = websdr_search_rows($pdo, $matchAnd, $from, $to, $limit);
    if (!$rows) {
        $matchOr = websdr_fts_match($q, 'or');
        if ($matchOr !== '' && $matchOr !== $matchAnd) {
            $rows = websdr_search_rows($pdo, $matchOr, $from, $to, $limit);
            if ($rows) {
                $matchMode = 'soft';
            }
        }
    }
    if ($rows && websdr_classify_query($q) === 'callsign') {
        $matchMode = 'callsign';
    }
} catch (Throwable $e) {
    http_response_code(500);
    echo json_encode(['ok' => false, 'error' => 'query'], JSON_UNESCAPED_UNICODE);
    exit;
}

$hits = [];
foreach ($rows as $r) {
    $relay = (string)($r['relay'] ?? '');
    if ($authUser !== null && $relay !== '' && !websdr_user_allows_relay($authUser, $relay)) {
        continue;
    }
    $day = (string)($r['day'] ?? '');
    $mp3 = (string)($r['mp3'] ?? '');
    if ($mp3 === '') {
        $mp3 = ($r['stem'] ?? '') . '.mp3';
    }
    $recDir = 'rec/' . $relay . '/' . $day;
    $hits[] = [
        'stem' => (string)($r['stem'] ?? ''),
        'id' => (string)($r['stem'] ?? ''),
        'relay_id' => $relay,
        'relay_name' => (string)(($r['relay_name'] ?? '') !== '' ? $r['relay_name'] : $relay),
        'day' => $day,
        'start_utc' => (string)($r['start_utc'] ?? ''),
        'duration_s' => (float)($r['duration_s'] ?? 0),
        'mp3' => $mp3,
        'mp3_url' => $recDir . '/' . $mp3,
        'text_snip' => (string)($r['text_snip'] ?? ''),
        'text' => (string)($r['text'] ?? ''),
        'match_mode' => $matchMode,
    ];
}

echo json_encode([
    'ok' => true,
    'q' => $q,
    'hits' => $hits,
    'count' => count($hits),
    'match_mode' => $matchMode,
], JSON_UNESCAPED_UNICODE);
