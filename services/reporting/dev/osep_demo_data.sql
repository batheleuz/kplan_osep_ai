-- Jeu de démonstration pour tester le service de rapports en dev (après dev/osep_schema.sql). Les statuts sont des
-- codes d'exemple : `STATUS_LABELS` du service les traduit en libellés.
-- Cas couverts : sur-engagement, retards, projet sans ligne budgétaire, projet supprimé (ignoré), écritures
-- supprimées ou sans allocation (ignorées), programme avec ses propres lignes.

SET @t = '2026-01-01 00:00:00';

INSERT INTO program (id, name, allocated_budget, description, currency, acronym, created_at, updated_at) VALUES
  (1, 'Programme Sénégal Numérique', 8500000000,
   '<p>Programme de transformation numérique : <strong>connectivité</strong> et services publics en ligne.</p>',
   'XOF', 'PSN', @t, @t);

INSERT INTO project (id, department_id, program_id, name, description, acronym, status, start_date, end_date,
                     progress, currency, created_at, updated_at, deleted_at) VALUES
  (42, 1, 1, 'Programme national de connectivité rurale', 'Déploiement de la couverture 4G dans 300 villages.',
   'PNCR', 'in_progress', '2026-01-01', '2026-12-31', 40.00, 'XOF', @t, @t, NULL),
  (43, 1, 1, 'Plateforme e-services', 'Portail unique des démarches administratives.',
   'PES', 'planned', '2027-01-01', '2027-12-31', NULL, 'XOF', @t, @t, NULL),
  (44, 1, 1, 'Projet supprimé', NULL, 'SUPP', 'in_progress', '2025-01-01', '2025-06-30', 10.00, 'XOF', @t, @t, @t),
  (45, 2, NULL, 'Centre de données national', NULL, 'CDN', 'in_progress', '2025-01-01', '2026-06-30', 70.00, NULL,
   @t, @t, NULL);

INSERT INTO component (id, project_id, name, acronym, duration, status, budget, start_date, end_date, progress,
                       created_at, updated_at, deleted_at) VALUES
  (1, 42, 'Infrastructures réseau', 'INFRA', 304, 'in_progress', 700000000, '2026-01-01', '2026-10-31', 35.00,
   @t, @t, NULL),
  (2, 42, 'Formation des opérateurs', 'FORM', 180, 'planned', 300000000, '2026-07-01', '2026-12-31', NULL,
   @t, @t, NULL),
  (3, 42, 'Composante supprimée', 'OLD', 10, 'in_progress', 1, NULL, NULL, NULL, @t, @t, @t);

-- Lignes budgétaires : PNCR (deux lignes, 1 Md), CDN (une ligne), programme PSN (ses propres lignes, 9 Md)
INSERT INTO budget_line (id, project_id, program_id, title, allocated_budget, identity_number, created_at, updated_at,
                         deleted_at) VALUES
  (1, 42, NULL, 'Équipements 4G', 600000000, 'BL-001', @t, @t, NULL),
  (2, 42, NULL, 'Génie civil', 400000000, 'BL-002', @t, @t, NULL),
  (3, 42, NULL, 'Ligne supprimée', 999000000, 'BL-003', @t, @t, @t),
  (4, 45, NULL, 'Bâtiment et énergie', 2000000000, 'BL-004', @t, @t, NULL),
  (5, NULL, 1, 'Enveloppe programme', 9000000000, 'BL-005', @t, @t, NULL);

INSERT INTO budget_allocation (id, budget_line_id, description, authorized_commitment, authorized_disbursement,
                               period_start, period_end, created_at, updated_at, deleted_at) VALUES
  (1, 1, 'Tranche 2026', 600000000, 600000000, '2026-01-01', '2026-12-31', @t, @t, NULL),
  (2, 2, 'Tranche 2026', 400000000, 400000000, '2026-01-01', '2026-12-31', @t, @t, NULL),
  (3, 2, 'Tranche annulée', 1, 1, '2026-01-01', '2026-12-31', @t, @t, @t),
  (4, 4, 'Tranche 2025-2026', 2000000000, 2000000000, '2025-01-01', '2026-06-30', @t, @t, NULL),
  (5, 5, 'Tranche programme', 9000000000, 9000000000, '2026-01-01', '2026-12-31', @t, @t, NULL);

-- PNCR : engagé 650 + 400 = 1 050 M (sur-engagement), décaissé 200 M ; les trois dernières écritures sont ignorées
-- (supprimée, sans allocation, allocation supprimée). CDN : engagé 1,8 Md, décaissé 1,7 Md. PSN : 5,1 et 3,2 Md.
INSERT INTO budget_log (budget_line_id, user_id, type, amount, log_date, created_at, updated_at, deleted_at,
                        budget_allocation_id) VALUES
  (1, 1, 'commitment', 650000000, @t, @t, @t, NULL, 1),
  (2, 1, 'commitment', 400000000, @t, @t, @t, NULL, 2),
  (1, 1, 'disbursement', 150000000, @t, @t, @t, NULL, 1),
  (2, 1, 'disbursement', 50000000, @t, @t, @t, NULL, 2),
  (1, 1, 'commitment', 777000000, @t, @t, @t, @t, 1),
  (1, 1, 'commitment', 888000000, @t, @t, @t, NULL, NULL),
  (2, 1, 'commitment', 999000000, @t, @t, @t, NULL, 3),
  (4, 1, 'commitment', 1800000000, @t, @t, @t, NULL, 4),
  (4, 1, 'disbursement', 1700000000, @t, @t, @t, NULL, 4),
  (5, 1, 'commitment', 5100000000, @t, @t, @t, NULL, 5),
  (5, 1, 'disbursement', 3200000000, @t, @t, @t, NULL, 5);
