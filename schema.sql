-- QuizGo｜CITY QUEST MySQL / MariaDB 正式資料表結構（與 SQLite 100% 欄位一致）

CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(64) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  nickname VARCHAR(64) NOT NULL,
  created_at DOUBLE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS game_rooms (
  room_id INT AUTO_INCREMENT PRIMARY KEY,
  room_code VARCHAR(16) NOT NULL UNIQUE,
  host_player_id VARCHAR(64) NOT NULL,
  selected_city INT NOT NULL DEFAULT 0,
  room_status VARCHAR(24) NOT NULL DEFAULT 'waiting',
  current_player_count INT NOT NULL DEFAULT 1,
  max_players INT NOT NULL DEFAULT 4,
  idle_warned TINYINT(1) NOT NULL DEFAULT 0,
  insufficient_deadline DOUBLE NULL,
  created_at DOUBLE NOT NULL,
  last_active_at DOUBLE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS room_players (
  id INT AUTO_INCREMENT PRIMARY KEY,
  room_id INT NOT NULL,
  player_id VARCHAR(64) NOT NULL,
  player_name VARCHAR(64) NOT NULL,
  selected_character INT NULL,
  is_ready TINYINT(1) NOT NULL DEFAULT 0,
  is_online TINYINT(1) NOT NULL DEFAULT 1,
  is_host TINYINT(1) NOT NULL DEFAULT 0,
  joined_at DOUBLE NOT NULL,
  UNIQUE KEY uq_room_player (room_id, player_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS games (
  game_id INT AUTO_INCREMENT PRIMARY KEY,
  room_id INT NOT NULL,
  city_id INT NOT NULL,
  game_status VARCHAR(24) NOT NULL DEFAULT 'playing',
  current_round INT NOT NULL DEFAULT 1,
  current_player_id VARCHAR(64) NULL,
  state_json LONGTEXT NOT NULL,
  seq INT NOT NULL DEFAULT 1,
  started_at DOUBLE NOT NULL,
  ended_at DOUBLE NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS game_events (
  event_id INT AUTO_INCREMENT PRIMARY KEY,
  game_id INT NOT NULL,
  player_id VARCHAR(64) NULL,
  event_type VARCHAR(48) NOT NULL,
  event_result TEXT NOT NULL,
  created_at DOUBLE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS game_results (
  result_id INT AUTO_INCREMENT PRIMARY KEY,
  game_id INT NOT NULL,
  player_id VARCHAR(64) NOT NULL,
  knowledge_points INT NOT NULL,
  territory_points INT NOT NULL,
  asset_points INT NOT NULL,
  total_score INT NOT NULL,
  rank_no INT NOT NULL,
  title_name VARCHAR(64) NULL,
  final_status VARCHAR(24) NOT NULL DEFAULT 'finished'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
