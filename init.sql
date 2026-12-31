\getenv app_password FT_APP_PW
CREATE ROLE fieldtrace LOGIN PASSWORD :'app_password';
ALTER DATABASE fieldtrace OWNER TO fieldtrace;
GRANT CREATE ON SCHEMA public TO fieldtrace;
