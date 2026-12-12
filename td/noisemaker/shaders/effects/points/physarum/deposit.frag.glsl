// Deposit Fragment Shader - Output agent color to trail

in vec4 vColor;
layout(location = 0) out vec4 fragColor;

void main() {
    fragColor = TDOutputSwizzle(vColor);
}
