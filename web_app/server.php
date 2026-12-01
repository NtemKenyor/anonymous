<?php
declare(strict_types=1);

// ---------- OUTPUT SAFETY ----------
// Never leak warnings/notices into the JSON body.
ini_set('display_errors', '0');
ini_set('log_errors', '1');
error_reporting(E_ALL);

// Kill any accidental whitespace output (BOM, trailing newlines in included files).
if (ob_get_level() === 0) { ob_start(); }

// ---------- ENV ----------
function loadEnv(string $path): void {
    if (!is_readable($path)) return;
    foreach (file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) as $line) {
        $line = trim($line);
        if ($line === '' || str_starts_with($line, '#')) continue;
        [$k, $v] = array_pad(explode('=', $line, 2), 2, '');
        $k = trim($k); $v = trim($v, " \t\"'");
        if ($k !== '' && getenv($k) === false) { putenv("$k=$v"); $_ENV[$k] = $v; }
    }
}
loadEnv(__DIR__ . '/.env');

$DB_HOST  = getenv('DB_HOST')  ?: '127.0.0.1';
$DB_NAME  = getenv('DB_NAME')  ?: 'anon_questions';
$DB_USER  = getenv('DB_USER')  ?: 'root';
$DB_PASS  = getenv('DB_PASS')  ?: '';
$IP_SALT  = getenv('IP_HASH_SALT') ?: 'insecure-default-salt';
$RL_WINDOW= (int)(getenv('RATE_LIMIT_WINDOW') ?: 600);
$RL_MAX   = (int)(getenv('RATE_LIMIT_MAX')    ?: 15);

// ---------- JSON RESPONSE ----------
// Single exit point. Clears any buffered junk before emitting JSON.
function jsonOut(int $code, array $body): void {
    while (ob_get_level() > 0) { ob_end_clean(); }
    if (!headers_sent()) {
        http_response_code($code);
        header('Content-Type: application/json; charset=utf-8');
        header('X-Content-Type-Options: nosniff');
        header('Cache-Control: no-store');
    }
    echo json_encode($body, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

// Catch ALL uncaught exceptions → JSON, never a 500-with-empty-body.
set_exception_handler(function (Throwable $e) {
    error_log('[server.php] ' . $e->getMessage() . "\n" . $e->getTraceAsString());
    jsonOut(500, ['ok' => false, 'error' => 'Internal server error']);
});

// Catch fatal errors (e.g. undefined class) → JSON.
register_shutdown_function(function () {
    $err = error_get_last();
    if ($err && in_array($err['type'], [E_ERROR, E_PARSE, E_CORE_ERROR, E_COMPILE_ERROR], true)) {
        error_log('[server.php fatal] ' . ($err['message'] ?? 'unknown'));
        jsonOut(500, ['ok' => false, 'error' => 'Fatal server error']);
    }
});

// ---------- CORS ----------
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Methods: GET, POST, OPTIONS');
header('Access-Control-Allow-Headers: Content-Type');
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

// ---------- DB ----------
function db(): PDO {
    static $pdo = null;
    if ($pdo instanceof PDO) return $pdo;
    global $DB_HOST, $DB_NAME, $DB_USER, $DB_PASS;
    $dsn = "mysql:host=$DB_HOST;dbname=$DB_NAME;charset=utf8mb4";
    $pdo = new PDO($dsn, $DB_USER, $DB_PASS, [
        PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        PDO::ATTR_EMULATE_PREPARES   => false,
    ]);
    return $pdo;
}

// ---------- INPUT ----------
function getInput(): array {
    $raw = file_get_contents('php://input');
    $ct  = $_SERVER['CONTENT_TYPE'] ?? '';
    if ($raw !== '' && stripos($ct, 'application/json') !== false) {
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            jsonOut(400, ['ok' => false, 'error' => 'Malformed JSON body']);
        }
        return $data;
    }
    return $_POST;
}

// ---------- HELPERS ----------
function clientIpHash(): string {
    global $IP_SALT;
    $ip = $_SERVER['HTTP_X_FORWARDED_FOR'] ?? $_SERVER['REMOTE_ADDR'] ?? '0.0.0.0';
    $ip = trim(explode(',', $ip)[0]);
    return hash('sha256', $ip . '|' . $IP_SALT);
}
function normalizeUsername(string $name): string {
    $name = strtolower(preg_replace('/[^a-zA-Z0-9_]/', '', $name) ?? '');
    return substr($name, 0, 32);
}
function emailToUserId(string $email): string {
    return hash('sha256', strtolower(trim($email)));
}
function isValidEmail(string $email): bool {
    return filter_var($email, FILTER_VALIDATE_EMAIL) !== false;
}
function isValidSha(string $v): bool {
    return (bool)preg_match('/^[a-f0-9]{64}$/', $v);
}

// ---------- ROUTER ----------
$action = $_GET['action'] ?? '';

// Any action that isn't `ping`/`list` requires POST.
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
if (!in_array($action, ['ping', 'list', 'latest', 'random' ], true) && $method !== 'POST') {
    jsonOut(405, ['ok' => false, 'error' => 'Method not allowed']);
}

switch ($action) {
    case 'ping':
        jsonOut(200, ['ok' => true, 'pong' => true, 'php' => PHP_VERSION]);
    case 'latest':
        handleLatest();  break;
    case 'random':
        handleRandom();  break;
    case 'register':
        handleRegister(); break;
    case 'submit':
        handleSubmit();   break;
    case 'list':
        handleList();     break;
    default:
        jsonOut(404, ['ok' => false, 'error' => 'Unknown action']);
}


// ---------- HANDLERS ----------
function handleRegister(): void {
    $data     = getInput();
    $email    = strtolower(trim((string)($data['email'] ?? '')));
    $username = normalizeUsername((string)($data['username'] ?? ''));

    if (!isValidEmail($email)) {
        jsonOut(400, ['ok' => false, 'error' => 'A valid email is required']);
    }

    $userId = emailToUserId($email);
    if ($username === '') {
        $username = normalizeUsername(explode('@', $email)[0]) ?: 'user_' . substr($userId, 0, 6);
    }

    $pdo = db();
    $stmt = $pdo->prepare('SELECT id FROM users WHERE username = ? AND id <> ?');
    $stmt->execute([$username, $userId]);
    if ($stmt->fetch()) {
        $username = substr($username, 0, 24) . '_' . substr($userId, 0, 4);
    }

    $stmt = $pdo->prepare(
        'INSERT INTO users (id, email, username) VALUES (?, ?, ?)
         ON DUPLICATE KEY UPDATE email = VALUES(email)'
    );
    $stmt->execute([$userId, $email, $username]);

    $stmt = $pdo->prepare('SELECT id, email, username FROM users WHERE id = ?');
    $stmt->execute([$userId]);
    $user = $stmt->fetch();
    if (!$user) jsonOut(500, ['ok' => false, 'error' => 'User row missing after insert']);

    jsonOut(201, [
        'ok'       => true,
        'userid'   => $user['id'],
        'email'    => $user['email'],
        'username' => $user['username'],
    ]);
}


/**
 * Resolve an author username to its user id, or emit a 400/404 and exit.
 * Shared by handleList / handleLatest / handleRandom.
 */
function resolveAuthorOrFail(string $authorUsername): string {
    $authorUsername = normalizeUsername($authorUsername);
    if ($authorUsername === '') {
        jsonOut(400, ['ok' => false, 'error' => 'author query param is required']);
    }
    $stmt = db()->prepare('SELECT id FROM users WHERE username = ?');
    $stmt->execute([$authorUsername]);
    $author = $stmt->fetch();
    if (!$author) {
        jsonOut(404, ['ok' => false, 'error' => 'Author not found']);
    }
    return (string)$author['id'];
}

/**
 * GET ?action=latest&author=<username>
 * Most recently received message for that author.
 */
function handleLatest(): void {
    $author = (string)($_GET['author'] ?? '');
    $recipientId = resolveAuthorOrFail($author);

    $stmt = db()->prepare(
        'SELECT id, author_username, message, created_at, is_read
         FROM messages
         WHERE recipient_id = ?
         ORDER BY created_at DESC, id DESC
         LIMIT 1'
    );
    $stmt->execute([$recipientId]);
    $row = $stmt->fetch();

    jsonOut(200, [
        'ok'      => true,
        'message' => $row ?: null,
    ]);
}

/**
 * GET ?action=random&author=<username>[&exclude_id=<id>]
 * One random message for that author, optionally excluding one id.
 */
function handleRandom(): void {
    $author = (string)($_GET['author'] ?? '');
    $recipientId = resolveAuthorOrFail($author);

    $excludeId = isset($_GET['exclude_id']) && ctype_digit((string)$_GET['exclude_id'])
        ? (int)$_GET['exclude_id']
        : 0;

    // Prefer a random pick that isn't the excluded one.
    // ORDER BY RAND() is fine at small inbox sizes; swap for a keyset strategy
    // (SELECT id ... OFFSET N) if inboxes grow into the tens of thousands.
    if ($excludeId > 0) {
        $stmt = db()->prepare(
            'SELECT id, author_username, message, created_at, is_read
             FROM messages
             WHERE recipient_id = ? AND id <> ?
             ORDER BY RAND()
             LIMIT 1'
        );
        $stmt->execute([$recipientId, $excludeId]);
        $row = $stmt->fetch();

        // Fallback: if the only message is the excluded one, return null
        // rather than the same whisper again.
        if (!$row) {
            $stmt = db()->prepare('SELECT COUNT(*) FROM messages WHERE recipient_id = ?');
            $stmt->execute([$recipientId]);
            if ((int)$stmt->fetchColumn() > 0) {
                jsonOut(200, ['ok' => true, 'message' => null]);
            }
        }
    } else {
        $stmt = db()->prepare(
            'SELECT id, author_username, message, created_at, is_read
             FROM messages
             WHERE recipient_id = ?
             ORDER BY RAND()
             LIMIT 1'
        );
        $stmt->execute([$recipientId]);
        $row = $stmt->fetch();
    }

    jsonOut(200, [
        'ok'      => true,
        'message' => $row ?: null,
    ]);
}


function handleSubmit(): void {
    global $RL_WINDOW, $RL_MAX;
    $data = getInput();

    $message        = trim((string)($data['message'] ?? ''));
    $authorUsername = normalizeUsername((string)($data['author_username'] ?? ''));
    $senderEmail    = strtolower(trim((string)($data['email'] ?? '')));
    $senderId       = trim((string)($data['userid'] ?? ''));

    if ($message === '') {
        jsonOut(400, ['ok' => false, 'error' => 'Message is required']);
    }
    if (mb_strlen($message) > 2000) {
        jsonOut(400, ['ok' => false, 'error' => 'Message too long (max 2000 chars)']);
    }
    if ($authorUsername === '') {
        jsonOut(400, ['ok' => false, 'error' => 'author_username is required']);
    }

    // Resolve the RECIPIENT from the author_username (the URL handle).
    $pdo = db();
    $stmt = $pdo->prepare('SELECT id FROM users WHERE username = ?');
    $stmt->execute([$authorUsername]);
    $author = $stmt->fetch();
    if (!$author) {
        jsonOut(404, ['ok' => false, 'error' => 'Author not found']);
    }
    $recipientId = $author['id'];

    // Sender identity is optional metadata.
    if ($senderEmail !== '' && $senderId === '') {
        $senderId = emailToUserId($senderEmail);
    }
    if ($senderId !== '' && !isValidSha($senderId)) {
        $senderId = '';
    }
    if ($senderEmail === '' && $senderId === '') {
        // The frontend always registers a sender, but if it slips through,
        // tell it so it can prompt.
        jsonOut(400, [
            'ok' => false,
            'error' => 'Sender email is required',
            'needs_email' => true,
        ]);
    }

    // Rate limit keyed by sender IP + author
    $ipHash = clientIpHash();
    $stmt = $pdo->prepare(
        'INSERT INTO rate_limits (ip_hash, recipient_id, window_start, count)
         VALUES (?, ?, NOW(), 1)
         ON DUPLICATE KEY UPDATE
            count = IF(TIMESTAMPDIFF(SECOND, window_start, NOW()) > ?, 1, count + 1),
            window_start = IF(TIMESTAMPDIFF(SECOND, window_start, NOW()) > ?, NOW(), window_start)'
    );
    $stmt->execute([$ipHash, $recipientId, $RL_WINDOW, $RL_WINDOW]);

    $stmt = $pdo->prepare('SELECT count FROM rate_limits WHERE ip_hash = ? AND recipient_id = ?');
    $stmt->execute([$ipHash, $recipientId]);
    // if ((int)$stmt->fetchColumn() > $RL_MAX) {
    //     jsonOut(429, ['ok' => false, 'error' => 'Too many messages. Slow down.']);
    // }

    // Insert the message. author_username column stores the SENDER's display
    // name if they provided one — for now, we use the sender email local part.
    $senderDisplay = $senderEmail !== '' ? explode('@', $senderEmail)[0] : null;

    $stmt = $pdo->prepare(
        'INSERT INTO messages (recipient_id, author_username, message, ip_hash)
         VALUES (?, ?, ?, ?)'
    );
    $stmt->execute([$recipientId, $senderDisplay, $message, $ipHash]);

    jsonOut(201, [
        'ok'      => true,
        'id'      => (int)$pdo->lastInsertId(),
        'message' => 'Sent!',
    ]);
}

// function handleList(): void {
//     $authorUsername = trim((string)($_GET['author'] ?? ''));
//     if ($authorUsername === '') {
//         jsonOut(400, ['ok' => false, 'error' => 'author query param is required']);
//     }
//     $pdo = db();
//     $stmt = $pdo->prepare('SELECT id FROM users WHERE username = ?');
//     $stmt->execute([normalizeUsername($authorUsername)]);
//     $author = $stmt->fetch();
//     if (!$author) jsonOut(404, ['ok' => false, 'error' => 'Author not found']);

//     $stmt = $pdo->prepare(
//         'SELECT id, author_username, message, created_at, is_read
//          FROM messages WHERE recipient_id = ?
//          ORDER BY created_at DESC LIMIT 100'
//     );
//     $stmt->execute([$author['id']]);
//     jsonOut(200, ['ok' => true, 'messages' => $stmt->fetchAll()]);
// }
function handleList(): void {
    $recipientId = resolveAuthorOrFail((string)($_GET['author'] ?? ''));
    $stmt = db()->prepare(
        'SELECT id, author_username, message, created_at, is_read
         FROM messages WHERE recipient_id = ?
         ORDER BY created_at DESC LIMIT 100'
    );
    $stmt->execute([$recipientId]);
    jsonOut(200, ['ok' => true, 'messages' => $stmt->fetchAll()]);
}
