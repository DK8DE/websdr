<?php
declare(strict_types=1);
/**
 * Gemeinsame Token-Prüfung für login.php / media.php / live-*.
 * Token = expiry.hmac(expiry, password_hash|auth_rev) – bei Passwortwechsel (neue Rev) ungültig.
 */
function websdr_auth_rev(): string
{
    return defined('WEBSDR_PLAYER_AUTH_REV') ? (string)WEBSDR_PLAYER_AUTH_REV : '';
}

function websdr_token_hmac(string $exp): string
{
    $key = (defined('WEBSDR_PLAYER_PASSWORD_HASH') ? (string)WEBSDR_PLAYER_PASSWORD_HASH : '')
        . '|' . websdr_auth_rev();
    return hash_hmac('sha256', $exp, $key);
}

function websdr_make_token(): string
{
    $exp = (string)(time() + 12 * 3600);
    return $exp . '.' . websdr_token_hmac($exp);
}

function websdr_check_token(?string $t): bool
{
    if ($t === null || $t === '' || !defined('WEBSDR_PLAYER_PASSWORD_HASH') || WEBSDR_PLAYER_PASSWORD_HASH === '') {
        return false;
    }
    $parts = explode('.', $t, 2);
    if (count($parts) !== 2) {
        return false;
    }
    $exp = (int)$parts[0];
    $now = time();
    if ($exp < $now || $exp > $now + 14 * 3600) {
        return false;
    }
    return hash_equals(websdr_token_hmac((string)$exp), $parts[1]);
}
