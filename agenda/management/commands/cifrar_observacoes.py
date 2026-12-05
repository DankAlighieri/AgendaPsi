from django.core.management.base import BaseCommand
from django.db import connection, transaction
 
from agenda.cifra import PREFIXO, cifrar
 
 
class Command(BaseCommand):
    help = (
        'Cifra as observações de consulta gravadas em texto puro antes da '
        'US17. Pode ser repetido: só mexe nas linhas ainda sem cifra.'
    )
 
    def handle(self, *args, **options):
        # SQL direto: o campo do modelo devolveria o texto puro como se
        # estivesse cifrado, e não dá para filtrar por ele.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                'SELECT id, observacao FROM observacao_consulta '
                'WHERE observacao NOT LIKE %s',
                [PREFIXO + '%'],
            )
            pendentes = cursor.fetchall()
            for pk, texto in pendentes:
                cursor.execute(
                    'UPDATE observacao_consulta SET observacao = %s WHERE id = %s',
                    [cifrar(texto), pk],
                )
        self.stdout.write(f'{len(pendentes)} observação(ões) cifrada(s).')
 