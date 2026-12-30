from flask import Flask, Response, request, send_from_directory
import os
import sys
from dotenv import load_dotenv
from time import sleep
import subprocess
import requests

app = Flask(__name__)

WORKDIR = '/ci-server'
REPOSITORY_URL = os.getenv('REPOSITORY_URL', 'https://github.com/Manual-Devops/Manual_Application.git')
TESTING_DIR = os.getenv('TESTING_DIR', 'test/')
STAGE_DIR = os.getenv('STAGE_DIR', 'stage/')
PRODUCTION_DIR = os.getenv('PRODUCTION_DIR', 'production/')
TEST_PORT = os.getenv('TEST_PORT', '8087')
ALLOWED_BRANCHES = {'weight', 'billing', 'master'}
BRANCH_BY_REF = {'refs/heads/' + branch: branch for branch in ALLOWED_BRANCHES}


def find(name, path):
    for root, dirs, files in os.walk(path):
        if name in files:
            return os.path.join(root, name)


def find_all(name, path):
    result = []
    for root, dirs, files in os.walk(path):
        if name in files:
            result.append(os.path.join(root, name))
    return result


def kill_compose(environment, app_name):
    os.system('docker-compose -p {}-{} kill'.format(environment, app_name))
    os.system('docker-compose -p {}-{} rm -f'.format(environment, app_name))


def start_test_stack(app_name, compose_path):
    """Leave the caller in the test directory only after a successful start."""
    project = 'test-{}'.format(app_name)
    previous_dir = os.getcwd()
    previous_port = os.environ.get('PORT')
    os.chdir(compose_path)
    started = False
    try:
        os.environ['PORT'] = TEST_PORT
        reset = 'docker-compose -p {0} down -v && docker-compose -p {0} rm -fv'.format(project)
        if os.system(reset) != 0:
            return False
        started = os.system('docker-compose -p {} up -d'.format(project)) == 0
        if not started:
            # Compose may have created some containers before it failed.
            kill_compose('test', app_name)
        return started
    finally:
        if not started:
            os.chdir(previous_dir)
            if previous_port is None:
                os.environ.pop('PORT', None)
            else:
                os.environ['PORT'] = previous_port


@app.route('/', methods=['GET'])
def index():
    return send_from_directory('', 'index.html')


@app.route('/log', methods=['GET'])
def log():
    docker_log = subprocess.check_output(['docker', 'container', 'ls']).decode('utf-8')
    return Response(docker_log, mimetype='text/plain')


def mailing():
    os.system('x=$(find . -name mailing.py | head -n 1) && python3 "$x"')


def start_deployment(environment, app_name, port, main_folder):
    """Start a promotion target without tearing down an existing deployment."""
    try:
        os.environ['PORT'] = port
        if os.system('docker-compose -p {}-{} up -d'.format(environment, app_name)) != 0:
            return False
        if environment == 'prod':
            mailing()
        return True
    finally:
        os.chdir(main_folder)


def configure_git():
    os.system('git remote add origin git@github.com:Test-Develeap/Develeap-B_Team-Development.git')


@app.route('/containers', methods=['GET'])
def containers():
    docker_ps = subprocess.check_output([
        'docker', 'ps', '--format', '{{.ID}}|{{.Names}}|{{.RunningFor}}|{{.Status}}|{{.Ports}}'
    ]).decode('utf-8')
    container_list = ''
    for container in docker_ps[:-1].split('\n'):
        container_data = container.split('|')
        container_list += '<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>'.format(
            container_data[0], container_data[1], container_data[2], container_data[3], container_data[4]
        )

    containers_table = '''
        <table>
            <tr>
                <td>Container ID</td>
                <td>Name</td>
                <td>Running for</td>
                <td>Status</td>
                <td>Ports</td>
            ''' + container_list + '''
        </table>
    '''
    response = Response(containers_table)
    response.headers['Access-Control-Allow-Origin'] = '*'
    return response


@app.route('/health', methods=['GET'])
def health():
    return Response(status=200)


@app.route('/config', methods=['GET'])
def config():
    return {
        'repository_url': REPOSITORY_URL,
        'testing_dir': TESTING_DIR,
        'stage_dir': STAGE_DIR,
        'production_dir': PRODUCTION_DIR,
        'test_port': TEST_PORT,
        'allowed_branches': sorted(ALLOWED_BRANCHES)
    }


@app.route('/payload', methods=['POST'])
def git_webhook():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return Response('Expected a JSON object', status=400)

    ref = data.get('ref')
    deleted = data.get('deleted', False)
    if not isinstance(ref, str) or not ref.strip():
        return Response('Expected a non-empty ref string', status=400)
    if not isinstance(deleted, bool):
        return Response('Expected a boolean deleted flag', status=400)

    branch = BRANCH_BY_REF.get(ref)
    if deleted or branch is None:
        return Response('Push ignored by CI', status=202)

    main_folder = os.getcwd()

    data['tests'] = {}

    os.system('rm -rf {}{}'.format(TESTING_DIR, branch))
    checkout = 'git clone {} --single-branch -b {} {}{}'.format(REPOSITORY_URL, branch, TESTING_DIR, branch)
    if os.system(checkout) != 0:
        return Response('Checkout failed', status=500)

    if branch == 'weight' or branch == 'billing':
        docker_file = find('Dockerfile', '{}{}'.format(TESTING_DIR, branch))
        if docker_file is None:
            return Response('Dockerfile not found for branch {}'.format(branch), status=500)
        docker_path = '/'.join(docker_file.split('/')[:-1])

        compose_file = find('docker-compose.yml', '{}{}'.format(TESTING_DIR, branch))
        if compose_file is None:
            return Response('docker-compose.yml not found for branch {}'.format(branch), status=500)
        compose_path = '/'.join(compose_file.split('/')[:-1])

        load_dotenv('{}/.env'.format(compose_path), override=True)
        stage_port = os.environ['PORT']

        if os.system('docker build -t {} ./{}'.format(branch, docker_path)) != 0:
            return Response('Image build failed', status=500)
        if not start_test_stack(branch, compose_path):
            return Response('Test stack startup failed', status=500)
        environment = 'test'

        print('Testing time!', file=sys.stderr)
        os.environ['TEST_URL'] = 'http://localhost'
        sleep(20)

        test_output = "Couldn't open the testing file!"
        try:
            test_output = subprocess.check_output(['python3', 'test/tests.py']).decode('utf-8')
        except Exception:
            os.system('docker-compose kill')
            os.system('docker-compose rm -f')
            print('Could not open testing file...', file=sys.stderr)

        kill_compose(environment, branch)
        data['tests'] = {'app_name': branch, 'test_result': test_output}
        requests.post('http://localhost:8084/log', json=data)

        if test_output.strip('\n') == '0':
            print('Tests passed. Deploying to staging.', file=sys.stderr)
            if not start_deployment('stage', branch, stage_port, main_folder):
                return Response('Staging deployment failed', status=500)
            if os.system('rm -rf {}{} && cp -R {}/ {}{}'.format(STAGE_DIR, branch, compose_path, STAGE_DIR, branch)) != 0:
                return Response('Staging deployment copy step failed', status=500)
        else:
            print("Tests have failed. Once the tests will succeed, it'll upload to staging env", file=sys.stderr)
            print(test_output, file=sys.stderr)
            os.chdir(main_folder)

    if branch == 'master':
        compose_files = find_all('docker-compose.yml', '{}{}'.format(TESTING_DIR, branch))
        compose_paths = [('/').join(file.split('/')[:-1]) for file in compose_files]

        for path in compose_paths:
            environment = 'test'
            if path.find('devops') != -1:
                continue

            load_dotenv(dotenv_path='{}/.env'.format(path), override=True)
            app_name = os.environ['IMAGE_NAME']
            prod_port = os.environ['PROD_PORT']

            docker_path = '/'.join(find('Dockerfile', path).split('/')[:-1])
            if os.system('docker build -t {} ./{}'.format(app_name, docker_path)) != 0:
                return Response('Image build failed', status=500)
            if not start_test_stack(app_name, path):
                return Response('Test stack startup failed', status=500)

            print('Running tests...', file=sys.stderr)
            os.environ['TEST_URL'] = 'http://localhost'
            sleep(20)

            test_output = 'Could not open test file.'
            try:
                test_output = subprocess.check_output(['python3', 'test/tests.py']).decode('utf-8')
            except Exception:
                os.system('docker-compose kill')
                os.system('docker-compose rm -f')
                print('Could not open test file.', file=sys.stderr)

            kill_compose(environment, app_name)
            data['tests'] = {'app_name': app_name, 'test_result': test_output}
            requests.post('http://localhost:8084/log', json=data)

            if test_output.strip('\n') == '0':
                print('Tests passed. Deploying to production.', file=sys.stderr)
                if not start_deployment('prod', app_name, prod_port, main_folder):
                    return Response('Production deployment failed', status=500)
                if os.system('rm -rf {}{} && cp -R {}/ {}{}'.format(PRODUCTION_DIR, app_name, path, PRODUCTION_DIR, app_name)) != 0:
                    return Response('Production deployment copy step failed', status=500)
            else:
                print('Tests failed!\nThis build is not going to production.', file=sys.stderr)
                print(test_output, file=sys.stderr)
                os.chdir(main_folder)
                continue

    return Response(status=200)


if __name__ == '__main__':
    app.run(debug=True, threaded=False)
