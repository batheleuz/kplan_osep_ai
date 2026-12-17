# Initialisation de la base MySQL de DEV (première création du volume seulement), lancée par l'image mysql:8.4.
# Un schéma par service propriétaire de données ; aujourd'hui seul le chat RAG en a un (`rag`, créé par l'image avec
# MYSQL_DATABASE). Son utilisateur n'a de droits que sur ce schéma : aucun autre service n'y accède.
# Fichier non exécutable : il est chargé par l'entrypoint, qui fournit `docker_process_sql`.

docker_process_sql <<SQL
-- Chat RAG : tables des conversations, créées par le service à son démarrage (ni DELETE ni DROP)
CREATE USER IF NOT EXISTS 'rag'@'%' IDENTIFIED BY '${MYSQL_RAG_PASSWORD}';
GRANT CREATE, SELECT, INSERT, UPDATE, INDEX, REFERENCES ON \`${MYSQL_DATABASE}\`.* TO 'rag'@'%';
SQL
