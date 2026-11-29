-- SQL Server. The portfolios the model manages on the as-of date, with each one's budget.
SELECT p.portfolio_id,
       p.budget
FROM   contoso.portfolios p
WHERE  p.open_date <= %(as_of_date)s
  AND  (p.close_date IS NULL OR p.close_date > %(as_of_date)s)
