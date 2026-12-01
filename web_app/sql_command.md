-- Create database
CREATE DATABASE IF NOT EXISTS anon_questions
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE anon_questions;

-- Users table (identified by SHA of email)
CREATE TABLE IF NOT EXISTS users (
    id CHAR(64) PRIMARY KEY,               -- sha256 of email
    email VARCHAR(255) NOT NULL,
    username VARCHAR(64) NOT NULL UNIQUE,  -- the ?auth= handle
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_username (username)
) ENGINE=InnoDB;

-- Messages table
CREATE TABLE IF NOT EXISTS messages (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    recipient_id CHAR(64) NOT NULL,        -- FK to users.id
    author_username VARCHAR(64) NULL,      -- resolved from ?auth=, nullable (anon)
    message TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ip_hash CHAR(64) NULL,                 -- optional rate-limit / abuse control
    is_read TINYINT(1) DEFAULT 0,
    CONSTRAINT fk_recipient
        FOREIGN KEY (recipient_id) REFERENCES users(id)
        ON DELETE CASCADE,
    INDEX idx_recipient_created (recipient_id, created_at),
    INDEX idx_unread (recipient_id, is_read)
) ENGINE=InnoDB;

-- Optional: simple rate-limit tracking per IP per recipient (rolling 10 min)
CREATE TABLE IF NOT EXISTS rate_limits (
    ip_hash CHAR(64) NOT NULL,
    recipient_id CHAR(64) NOT NULL,
    window_start TIMESTAMP NOT NULL,
    count INT UNSIGNED NOT NULL DEFAULT 1,
    PRIMARY KEY (ip_hash, recipient_id)
) ENGINE=InnoDB;