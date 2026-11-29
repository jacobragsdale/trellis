-- SQL Server. The positions of a batch of portfolios at the end of the as-of date.
SELECT p.portfolio_id,
       p.item_id,
       p.amount
FROM   contoso.positions p
WHERE  p.portfolio_id IN (SELECT id FROM OPENJSON(%(portfolios)s) WITH (id VARCHAR(64) '$'))
  AND  p.as_of_date = %(as_of_date)s
