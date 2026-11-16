# Android build image for video_streamer (amd64: Google ships no linux-arm64 aapt2).
FROM --platform=linux/amd64 ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive ANDROID_HOME=/opt/android-sdk ANDROID_SDK_ROOT=/opt/android-sdk
RUN apt-get update && apt-get install -y --no-install-recommends openjdk-17-jdk-headless unzip wget ca-certificates git \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir -p $ANDROID_HOME/cmdline-tools && cd /tmp \
    && wget -q https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip -O cl.zip \
    && unzip -q cl.zip -d $ANDROID_HOME/cmdline-tools && mv $ANDROID_HOME/cmdline-tools/cmdline-tools $ANDROID_HOME/cmdline-tools/latest && rm cl.zip
ENV PATH=$PATH:$ANDROID_HOME/cmdline-tools/latest/bin
RUN yes | sdkmanager --licenses >/dev/null && sdkmanager "platforms;android-35" "build-tools;34.0.0" "build-tools;35.0.0" "platform-tools"
RUN cd /tmp && wget -q https://services.gradle.org/distributions/gradle-8.10.2-bin.zip -O g.zip \
    && unzip -q g.zip -d /opt && mv /opt/gradle-8.10.2 /opt/gradle && rm g.zip
ENV PATH=$PATH:/opt/gradle/bin
WORKDIR /work
