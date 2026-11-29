-- SQL Server. The score of each item in a batch of item ids on the as-of date.
SELECT s.item_id,
       s.score
FROM   contoso.item_scores s
WHERE  s.item_id IN (SELECT id FROM OPENJSON(%(item_ids)s) WITH (id VARCHAR(64) '$'))
  AND  s.as_of_date = %(as_of_date)s
