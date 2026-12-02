# Manual do Motorista — Uber Simulator

Regras fictícias de uma plataforma de mobilidade de exemplo, usadas pelo RAG do chat do admin.
A seção "Sinal, GPS e inatividade" descreve o comportamento real do sistema.

## Cadastro e primeiro acesso

Para dirigir na plataforma, o motorista precisa ter pelo menos 21 anos, carteira de habilitação
há no mínimo 2 anos e um veículo fabricado há no máximo 10 anos. O cadastro é aprovado em até
3 dias úteis.

No app, o motorista entra com um identificador único (driver_id), escolhe a cidade e permite o
acesso à localização. Sem a permissão de localização o app não fica online.

## Sinal, GPS e inatividade

Enquanto está online, o app envia a posição do motorista ao servidor. Para economizar bateria e
dados, o app só envia uma nova posição quando o motorista se desloca pelo menos 10 metros.
Deslocamentos menores são tratados como ruído do GPS.

Parado, o motorista continua enviando um sinal de vida (heartbeat) a cada 30 segundos, com a
mesma posição. Isso prova ao servidor que o app continua aberto e conectado.

Se o servidor ficar 5 minutos sem nenhum sinal do motorista, ele é considerado inativo e é
removido do mapa da operação. Para voltar, basta reabrir o app: a primeira posição enviada o
coloca de volta no mapa. O histórico de posições nunca é apagado.

Em túneis ou áreas sem cobertura, o motorista deve seguir a corrida normalmente. Quedas de sinal
menores que 5 minutos não têm nenhuma consequência.

## Tarifas por cidade

Cada corrida tem uma tarifa base, um valor por quilômetro e um valor por minuto. A tarifa mínima
vale para corridas curtas.

- São Paulo: base R$ 5,00, R$ 1,80 por km, R$ 0,35 por minuto, mínima R$ 9,00.
- New York: base US$ 3,00, US$ 1,75 por milha, US$ 0,35 por minuto, mínima US$ 8,00.
- London: base £ 2,50, £ 1,25 por milha, £ 0,20 por minuto, mínima £ 6,00.
- Tokyo: base ¥ 500, ¥ 280 por km, ¥ 50 por minuto, mínima ¥ 900.
- Lagos: base ₦ 800, ₦ 250 por km, ₦ 30 por minuto, mínima ₦ 1.500.
- Sydney: base A$ 3,50, A$ 1,45 por km, A$ 0,40 por minuto, mínima A$ 10,00.

A plataforma retém 20% de cada corrida como taxa de serviço. Em horários de alta demanda o valor
da corrida pode ser multiplicado pela tarifa dinâmica, até no máximo 2,5 vezes.

## Cancelamento

O passageiro pode cancelar sem custo até 2 minutos depois de o motorista aceitar a corrida.
Depois disso, paga uma taxa de cancelamento que vai integralmente para o motorista.

O motorista pode cancelar sem penalidade se o passageiro não aparecer no local de embarque depois
de 5 minutos de espera. Nesse caso o motorista recebe a taxa de cancelamento.

Fora dessa situação, cada cancelamento feito pelo motorista conta na taxa de cancelamento dele.
Acima de 10% de corridas canceladas em 7 dias, o motorista recebe um aviso. Acima de 15%, a conta
fica suspensa por 24 horas.

Regra especial de London: por exigência da regulação local, o motorista não pode cancelar uma
corrida já aceita sem justificativa, mesmo antes dos 5 minutos. Todo cancelamento sem justificativa
em London gera multa de £ 10 descontada do repasse semanal. Justificativas aceitas: passageiro
ausente após 5 minutos, passageiro com comportamento agressivo ou veículo com defeito.

## Aeroportos

Embarques em aeroportos só podem ser feitos nas áreas autorizadas, nunca na calçada do terminal:

- São Paulo (Guarulhos): estacionamento do Terminal 2, piso térreo, faixa azul.
- New York (JFK): áreas "App Rides" de cada terminal.
- London (Heathrow): estacionamentos de curta permanência dos terminais 2, 3, 4 e 5.
- Tokyo (Haneda): ponto de táxi por aplicativo do Terminal 3, saída 1.
- Lagos (Murtala Muhammed): estacionamento do terminal internacional, setor B.
- Sydney (Kingsford Smith): "Rideshare pick-up" dos terminais doméstico e internacional.

Taxas de aeroporto cobradas pela administração local são somadas à corrida e repassadas
integralmente ao aeroporto.

## Acidentes e emergências

Em caso de acidente, a prioridade é a segurança: pare em local seguro, ligue o pisca-alerta e,
se houver feridos, chame o serviço de emergência local antes de qualquer outra coisa.

Depois, registre o acidente no app em até 24 horas, com fotos dos veículos e, se houver, o número
do boletim de ocorrência. O seguro da plataforma cobre passageiros e terceiros durante corridas
em andamento; danos ao veículo do motorista seguem o seguro dele.

Em situação de risco, o botão de emergência do app compartilha a localização em tempo real com
a central de operações, que acompanha o motorista até a situação ser resolvida.

## Avaliação e conduta

Passageiros e motoristas se avaliam com notas de 1 a 5 ao fim de cada corrida. Motoristas com
média abaixo de 4,6 nas últimas 100 corridas recebem orientação. Abaixo de 4,3, a conta é
desativada até a conclusão de um curso de reciclagem.

Não é permitido fumar no veículo, recusar passageiros com animal de assistência nem pedir
pagamento fora do app.

## Pagamentos

Os ganhos da semana (segunda a domingo) são repassados toda quarta-feira na conta bancária
cadastrada. O motorista pode antecipar o saque até 5 vezes por dia, com tarifa de 1% por saque.
Gorjetas vão 100% para o motorista e não pagam taxa de serviço.
