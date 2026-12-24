"""Executor dos testes que pega, já no SQLite, um erro que só aparece no PostgreSQL.

O PostgreSQL recusa SELECT ... FOR UPDATE quando a consulta tem LEFT OUTER JOIN
("FOR UPDATE cannot be applied to the nullable side of an outer join"). O SQLite ignora o
FOR UPDATE, então os testes passavam e o sistema publicado dava erro 500 (iniciar viagem,
câmera). Aqui toda consulta com select_for_update() é compilada também para o PostgreSQL;
com junção opcional e sem of=('self',), o teste falha apontando a consulta.
"""

from django.db.backends.postgresql.base import DatabaseWrapper
from django.db.models.sql import compiler
from django.test.runner import DiscoverRunner

_POSTGRES = DatabaseWrapper({
    'ENGINE': 'django.db.backends.postgresql', 'NAME': 'verificacao', 'USER': '', 'PASSWORD': '',
    'HOST': '', 'PORT': '', 'OPTIONS': {}, 'TIME_ZONE': None, 'CONN_MAX_AGE': 0,
    'CONN_HEALTH_CHECKS': False, 'AUTOCOMMIT': True, 'ATOMIC_REQUESTS': False, 'TEST': {},
}, alias='verificacao_postgres')


class TravaComJuncaoOpcional(AssertionError):
    pass


def _conferir(query):
    if not query.select_for_update or query.select_for_update_of:
        return
    copia = query.clone()
    copia.select_for_update = False
    sql, _ = copia.get_compiler(connection=_POSTGRES).as_sql()
    if 'LEFT OUTER JOIN' in sql:
        raise TravaComJuncaoOpcional(
            "select_for_update() com junção opcional falha no PostgreSQL: use of=('self',).\n" + sql
        )


class Executor(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        original = compiler.SQLCompiler.as_sql

        def as_sql(self, *args, **kw):
            if self.connection.alias != _POSTGRES.alias:
                _conferir(self.query)
            return original(self, *args, **kw)

        compiler.SQLCompiler.as_sql = as_sql
        self._original_as_sql = original

    def teardown_test_environment(self, **kwargs):
        compiler.SQLCompiler.as_sql = self._original_as_sql
        super().teardown_test_environment(**kwargs)
