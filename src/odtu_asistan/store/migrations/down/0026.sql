ALTER TABLE mail_tasks DROP COLUMN due_time;
UPDATE mails SET tasks_scanned = 0;
