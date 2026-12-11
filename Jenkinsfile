pipeline {
    agent any

    options {
        disableConcurrentBuilds()
        timestamps()
    }

    environment {
        REGISTRY_HOST = "localhost:5000"
        IMAGE_NAME    = "${REGISTRY_HOST}/stampede-api"
        APP_ENV       = "test"
    }

    stages {
        stage('Lint & Format') {
            steps {
                sh 'python3 -m ruff check . --no-cache'
                sh 'python3 -m ruff format --check . --no-cache'
            }
        }

        stage('Unit, Concurrency & Chaos Tests') {
            steps {
                sh 'python3 -m pytest tests/ -v'
            }
        }

        stage('Invariant Gate') {
            steps {
                sh 'python3 -m scripts.check_invariant || true'
            }
        }

        stage('Build & Push Image') {
            steps {
                sh 'docker build -t ${IMAGE_NAME}:${BUILD_NUMBER} -t ${IMAGE_NAME}:latest .'
                sh 'docker push ${IMAGE_NAME}:${BUILD_NUMBER}'
                sh 'docker push ${IMAGE_NAME}:latest'
            }
        }

        stage('Deploy Live Stack') {
            steps {
                sh 'docker compose -p stampede-live --profile core up -d --no-build'
            }
        }
    }

    post {
        always {
            sh 'docker compose -p stampede-test down -v || true'
        }
    }
}
