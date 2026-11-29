<?php
declare(strict_types=1);
/**
 * Icecast-ähnlicher Dauerstream: live-stream.php?relay=ID
 *
 * Fügt die vom Pi gepushten MP3-Segmente fortlaufend zu einem MP3-Stream zusammen
 * (audio/mpeg), abspielbar in <audio>, VLC, Radio-Apps usw.
 * Hinweis: Jeder Hörer belegt einen PHP-Prozess; die Anzahl wird begrenzt (WEBSDR_LIVE_STREAM_MAX).
 * Manche Hoster begrenzen Laufzeit/Pufferung – dann nutzt der Player den eingebauten Web-Audio-Modus.
 */
$config = __DIR__ . '/live-auth.php';
if (is_file($config)) {
    require $config;
}
if (!defined('WEBSDR_LIVE_ENABLED') || !WEBSDR_LIVE_ENABLED) {
    http_response_code(503);
    exit('live disabled');
}
$pa = __DIR__ . '/player-auth.php';
if (is_file($pa)) {
    require_once $pa;
}
if (defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED) {
    $t = (string)($_GET['auth'] ?? '');
    $parts = explode('.', $t, 2);
    $ok = false;
    if (count($parts) === 2 && defined('WEBSDR_PLAYER_PASSWORD_HASH')) {
        $exp = (int)$parts[0];
        $ok = $exp >= time() && $exp <= time() + 14 * 3600
            && hash_equals(hash_hmac('sha256', (string)$exp, WEBSDR_PLAYER_PASSWORD_HASH), $parts[1]);
    }
    if (!$ok) {
        http_response_code(401);
        exit('auth');
    }
}
$allowed = array_values(array_filter(explode(',', defined('WEBSDR_LIVE_RELAYS') ? (string)WEBSDR_LIVE_RELAYS : '')));
$relay = (string)($_GET['relay'] ?? '');
if (!preg_match('/^[A-Za-z0-9_-]{1,64}$/', $relay) || !in_array($relay, $allowed, true)) {
    http_response_code(404);
    exit('relay');
}
$maxStreams = defined('WEBSDR_LIVE_STREAM_MAX') ? max(1, (int)WEBSDR_LIVE_STREAM_MAX) : 4;
$dir = __DIR__ . '/live';
$rdir = $dir . '/' . $relay;
@mkdir($dir, 0755, true);

// Slot-Zähler über Lock-Dateien
$slotFh = null;
for ($i = 0; $i < $maxStreams; $i++) {
    $fh = @fopen($dir . '/.stream-slot-' . $i, 'c');
    if ($fh && flock($fh, LOCK_EX | LOCK_NB)) {
        $slotFh = $fh;
        break;
    }
    if ($fh) {
        fclose($fh);
    }
}
if ($slotFh === null) {
    http_response_code(503);
    header('Retry-After: 10');
    exit('busy');
}

@set_time_limit(0);
ignore_user_abort(false);
while (ob_get_level() > 0) {
    @ob_end_clean();
}
header('Content-Type: audio/mpeg');
header('Cache-Control: no-store');
header('X-Accel-Buffering: no');
header('Access-Control-Allow-Origin: *');
header('icy-name: WebSDR ' . $relay);

$last = -1;
$start = time();
$idle = 0;
$maxSeconds = 55 * 60;
while (!connection_aborted() && (time() - $start) < $maxSeconds) {
    @touch($dir . '/.want-' . $relay);
    $idx = is_file($rdir . '/index.json') ? json_decode((string)@file_get_contents($rdir . '/index.json'), true) : null;
    $sent = false;
    if (is_array($idx) && !empty($idx['segs'])) {
        $segs = $idx['segs'];
        if ($last < 0) {
            // Einstieg: letztes Segment (kleine Startverzögerung)
            $segs = array_slice($segs, -2);
            $last = (int)$segs[0]['s'] - 1;
        }
        foreach ($segs as $seg) {
            $n = (int)$seg['s'];
            if ($n <= $last) {
                continue;
            }
            $data = @file_get_contents($rdir . '/seg-' . $n . '.mp3');
            if ($data === false) {
                $last = $n;
                continue;
            }
            // Preroll-Bytes (Dekoder-Aufwärmen) für Dauerstream entfernen
            echo substr($data, (int)($seg['pb'] ?? 0));
            $last = $n;
            $sent = true;
        }
        if ($sent) {
            flush();
        }
    }
    $idle = $sent ? 0 : $idle + 1;
    if ($idle > 120) {
        break; // ~30 s ohne neue Daten
    }
    usleep(250000);
}
flock($slotFh, LOCK_UN);
fclose($slotFh);
