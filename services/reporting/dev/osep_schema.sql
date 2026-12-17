-- Tables de l'application OSEP lues par le service de rapports, d'après leurs `describe` (dev et tests seulement :
-- en prod, la base appartient à l'application). Seules les colonnes et les index utiles sont repris tels quels.

CREATE TABLE program (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name varchar(255) NOT NULL,
  allocated_budget bigint NOT NULL,
  description longtext,
  currency varchar(3) NOT NULL,
  acronym varchar(50) NOT NULL UNIQUE,
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  organization_id int,
  delivery_unit_monitor_id int
);

CREATE TABLE project (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  department_id int NOT NULL,
  program_id int,
  name varchar(255) NOT NULL,
  description longtext,
  acronym varchar(50) UNIQUE,
  type varchar(255),
  status varchar(25),
  start_date date NOT NULL,
  end_date date,
  progress decimal(5,2),
  currency varchar(10),
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  previous_status varchar(25),
  KEY (department_id),
  KEY (program_id)
);

CREATE TABLE component (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  project_id int,
  name varchar(255) NOT NULL,
  acronym varchar(25) UNIQUE,
  weighting int,
  duration int NOT NULL,
  status varchar(25),
  description longtext,
  budget double,
  start_date date,
  end_date date,
  progress decimal(5,2),
  remaining_duration int,
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  KEY (project_id)
);

CREATE TABLE budget_line (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  project_id int,
  program_id int,
  title varchar(255) NOT NULL,
  allocated_budget bigint NOT NULL,
  funding_type varchar(100),
  funding_partner varchar(150),
  comment longtext,
  identity_number varchar(30) NOT NULL,
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  KEY (project_id),
  KEY (program_id)
);

CREATE TABLE budget_allocation (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  budget_line_id int NOT NULL,
  description longtext NOT NULL,
  authorized_commitment bigint NOT NULL,
  authorized_disbursement bigint NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  planned tinyint(1),
  KEY (budget_line_id)
);

CREATE TABLE budget_log (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  budget_line_id int NOT NULL,
  user_id int NOT NULL,
  activity_id int,
  type varchar(255) NOT NULL,
  amount bigint NOT NULL,
  log_date datetime NOT NULL,
  description longtext,
  analytic_code varchar(100),
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  budget_allocation_id int,
  KEY (budget_line_id),
  KEY (user_id),
  KEY (activity_id),
  KEY (budget_allocation_id)
);
