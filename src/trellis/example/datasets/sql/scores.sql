-- SQL Server. Every item's score on the as-of date.
SELECT s.item_id,
       s.score
FROM   contoso.item_scores s
WHERE  s.as_of_date = %(as_of_date)s
