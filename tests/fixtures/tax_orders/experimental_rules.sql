INSERT INTO tank.tax_classes(code,name) VALUES('beer','Beer');
INSERT INTO tank.tax_rules(id,country,state,city,class_code,target,tax_type,basis,fixed_amount,payer,start_date,end_date,
 form_code,frequency,due_day,portal,form_line,source_url,source_date)
VALUES ('fixture-local','US','CO','Fixture City','beer','product','special','per_item',1.50,'retailer','2026-11-01','2026-11-30',
 'fixture-local','monthly',20,'https://example.invalid','1','https://example.invalid/published',DATE '2026-11-01');
